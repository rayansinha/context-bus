# Context Bus

Shared memory for your AI assistants. Save a decision in Claude, and Meta's Muse can find it.

## Architecture

```mermaid
flowchart LR
    claude["Claude app"]
    muse["Meta Muse"]
    gpt["ChatGPT<br/>(untested)"]
    code["Claude Code"]
    script["Scripts"]

    subgraph server["Context Bus (FastAPI)"]
        mcp["MCP<br/>/mcp"]
        rest["REST<br/>/context"]
        auth["Identify<br/>user"]
        store["Save and<br/>search"]
    end

    embed["Embeddings<br/>MiniLM / Cohere"]
    db[("Postgres<br/>+ pgvector")]

    claude -->|OAuth| mcp
    muse -->|OAuth| mcp
    gpt -->|OAuth| mcp
    code -->|API key| mcp
    script -->|API key| rest
    mcp --> auth
    rest --> auth
    auth --> store
    store <--> embed
    store <--> db

    classDef client fill:#dbeafe,stroke:#2563eb,color:#0f172a
    classDef core fill:#ccfbf1,stroke:#0f766e,color:#0f172a
    classDef data fill:#fef3c7,stroke:#b45309,color:#0f172a
    class claude,muse,gpt,code,script client
    class mcp,rest,auth,store core
    class embed,db data
    style server fill:transparent,stroke:#0f766e
```

Every request is tied to one user before it reaches any notes. Each search ranks that user's
notes by meaning and by keyword, then merges the two lists.

## Features

- **One endpoint.** Assistants connect over MCP; anything else can use the REST API.
- **Hybrid search.** Keyword and meaning rankings are merged. If the embedding provider is
  down, notes still save and keyword search still works.
- **Private by user.** Your key decides whose data you see. A caller cannot name another user.
- **Runs offline.** Local mode makes embeddings on your own machine.

## Run it locally

You need Docker.

```bash
python3 scripts/setup_env.py yourname   # writes .env and prints your API key
docker compose up --build
curl http://localhost:8000/health
```

The first save downloads a 90 MB model.

## Connect Claude Code

```bash
claude mcp add --transport http --scope user context-bus http://localhost:8000/mcp \
  --header "Authorization: Bearer YOUR_API_KEY"
```

Then ask: *"Save to context bus: the hero section should be blue"*, and in another session,
*"What did we decide about the hero?"*

## Deploy

Claude, Muse and ChatGPT need a public https address, so deploy before connecting them.

1. **Supabase:** create a project, open the SQL editor, and run
   `supabase/migrations/001_init.sql`. Under **Connect**, copy the **Session pooler**
   connection string and fill in your database password.
2. **Render:** choose **New > Blueprint** and pick this repo. Enter:

   | Variable | Value |
   | --- | --- |
   | `DATABASE_URL` | the Supabase string |
   | `API_KEYS` | `yourname:` followed by the output of `openssl rand -hex 32` |
   | `COHERE_API_KEY` | from the Cohere dashboard |
   | `PUBLIC_URL` | your `https://….onrender.com` address, no trailing slash |

   If Render gives you a different address than you expected, correct `PUBLIC_URL` and redeploy.

Free tier limits: a Cohere trial key allows 1,000 calls a month, and each save or search uses
one. Supabase pauses free projects after a week without activity.

## Connect the Claude app

Add a custom connector in Claude's settings with `https://your-address/mcp`, select **Connect**,
and paste your API key on the Context Bus page that opens.

## Connect Meta Muse

Muse sets up connectors in chat. Start a new chat and paste:

```
Create a custom connector named "Context Bus" for this remote MCP server:

URL: https://your-address/mcp
Transport: streamable HTTP
Authentication: OAuth with dynamic client registration and PKCE
Scopes: context offline_access

Open the sign-in page for me. When connected, list the tools. Store the refresh token
and use it when the access token expires.
```

Paste your API key only on the Context Bus page that opens, never in the chat.

## Connect ChatGPT

Not yet tested with a live ChatGPT account.

Custom GPT Actions have been retired, so this uses a custom MCP server.

1. In ChatGPT, open **Plugins**, select **+**, then **Add custom MCP server**.
2. Enter `https://your-address/mcp` and choose OAuth.
3. On the Context Bus page that opens, paste your API key once. ChatGPT gets its own token
   and never sees the key.

Availability depends on your ChatGPT plan and workspace settings.

## Connect something else

For any other app that supports remote MCP with OAuth, add its sign-in host to
`ALLOWED_REDIRECT_HOSTS`. Or use REST:

```bash
curl -X POST http://localhost:8000/context/add \
  -H "X-API-Key: YOUR_API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_id":"script","session_id":"demo","content":"The hero should be blue"}'

curl -X POST http://localhost:8000/context/get \
  -H "X-API-Key: YOUR_API_KEY" -H "Content-Type: application/json" \
  -d '{"query":"hero color"}'
```

Interactive API docs are at `/docs`.

## Limits to know about

- Notes are stored as plain text in your database. Do not save passwords or keys.
- One assistant reads what another wrote, so a malicious note could try to instruct it. The
  server tells assistants to treat notes as reference only, which lowers the risk but does not
  remove it.
- Users are listed in `API_KEYS`. There is no sign-up, so this suits you or a small team.
- Switching embedding provider leaves older notes findable by keyword only.

## License

MIT
