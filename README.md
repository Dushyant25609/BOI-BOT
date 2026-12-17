# Personal AI Assistant — MVP 0.1

A private Discord-based personal assistant with natural-language conversation, persistent chat history, PostgreSQL-backed reminders, priority-aware task tracking, and optional Gmail access through Google's official remote MCP server.

> Quick command reference: [`Commands.md`](Commands.md)

## MVP features

- `/ask`: chat with the assistant; it can create, list, and cancel reminders and create, list, update, and complete tasks through OpenAI function calling.
- Optional Gmail MCP: search/filter threads with Gmail query syntax, read threads, list labels/drafts/filters, create drafts, and send or reply after a Discord approval prompt.
- Plain-text chat in DMs with the app (servers and group DMs remain slash-command only).
- `/tasks`: show active tasks and tasks completed today.
- Priority- and deadline-driven task check-in reminders that collect progress updates; the assistant generates a concise task title from the description.
- Automatic daily task summary DM at 17:30 (`ASSISTANT_TIMEZONE`) with active tasks and tasks completed today; skipped on days with no tasks.
- `/reminders`: list pending reminders.
- `/cancel_reminder`: cancel a reminder by UUID.
- Reminder delivery through Discord DMs.
- Conversation history stored in PostgreSQL.
- Reminder rows and tasks survive restarts; a background dispatcher retries transient delivery failures.
- `/health` endpoint for database/API health checks.

This release does **not** implement permanent semantic memory, calendar, or multi-user onboarding. Gmail is opt-in through Google's official remote MCP server; see [Optional: Connect Gmail MCP](#5-optional-connect-gmail-mcp).

## Architecture

The app is a modular monolith: one Python package, one PostgreSQL database, and in-process Python calls between modules.

```text
Discord slash commands
        |
        v
Discord adapter (`modules/discord_bot/bot.py`)
        |
        v
Assistant orchestrator (`modules/assistant/orchestrator.py`)
        |                         \
        |                          OpenAI Responses API
        v
Native tool dispatcher (`modules/assistant/tools.py`)
        |
        +--> Reminder service (`modules/reminders/`) --> PostgreSQL
        |
        +--> Task service (`modules/tasks/`) --> Reminder service + PostgreSQL
        |
        +--> Conversation service (`modules/conversations/`) --> PostgreSQL
        |
        +--> Gmail service (`modules/gmail/`) --> Google Gmail MCP (`gmailmcp.googleapis.com`) + PostgreSQL

Reminder dispatcher (`modules/reminders/dispatcher.py`) --> Discord DM via adapter notifier
Task summary scheduler (`modules/tasks/scheduler.py`) --> Discord DM via adapter notifier at 17:30
Gmail send/reply approval --> Discord DM via adapter confirmation callback
FastAPI `/health` --> PostgreSQL
```

Module boundaries:

- `modules/conversations`: owns conversation history models and service.
- `modules/reminders`: owns reminder models, schemas, service, and dispatcher logic. The dispatcher receives a notifier callback instead of importing Discord. Task-linked reminders are identified by a nullable `task_id`.
- `modules/tasks`: owns task models, strict schemas, check-in schedule computation, service, daily summary formatting, and the 17:30 summary scheduler. It calls reminders only through the reminders module's public exports and receives a notifier callback instead of importing Discord.
- `modules/gmail`: owns Gmail OAuth token storage/refresh (`gmail_oauth_tokens`), the stateless Streamable HTTP MCP client, strict Gmail arg schemas, and response formatting. It imports no other domain module. Send/reply approval uses an injected confirmation callback from Discord.
- `modules/assistant`: owns the OpenAI orchestration loop, prompt, and tool definitions/dispatch. It calls conversations/gmail/reminders/tasks through their public exports.
- `modules/discord_bot`: Discord adapter, slash commands, allowlist, DM notification implementation, and the Gmail approval prompt/reply handler.
- `db/`: shared engine/session and declarative base only.

```text
src/personal_assistant/
  api.py / config.py
  db/                 # shared SQLAlchemy base, engine, SessionFactory
  modules/
    assistant/        # orchestrator.py, prompt.py, tools.py
    conversations/    # models.py, service.py
    gmail/            # models.py, schemas.py, oauth.py, client.py, service.py
    reminders/        # models.py, schemas.py, service.py, dispatcher.py
    tasks/            # models.py, schemas.py, service.py, scheduling.py, summary.py, scheduler.py
    discord_bot/      # bot.py, notifications.py
migrations/versions/
tests/
```

Module dependency rules are enforced by `tests/test_module_boundaries.py`.

The reminder service is ordinary Python application logic. The LLM can request it through strictly defined function tools; user identity is always supplied by the Discord interaction handler, never by the model.

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL 16+
- A Discord application/bot
- An OpenAI API key and an API model available to your account
- Optional Gmail: a Google Cloud project and a Google OAuth client configured for the Gmail MCP server

## 1. Configure Discord

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. Add a bot and copy its token.
3. Under OAuth2 URL Generator, select `bot` and `applications.commands` scopes.
4. Invite the bot to your private test server. Give it only the permissions it needs to use application commands and send messages/DMs.
5. Enable Developer Mode in Discord, right-click your user profile and copy your User ID.
6. Put that ID in `DISCORD_ALLOWED_USER_IDS`. The allowlist is enforced by the bot.

The bot uses slash commands and does not require the privileged Message Content Intent.

## 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env`:

```dotenv
DISCORD_BOT_TOKEN=your-discord-bot-token
DISCORD_ALLOWED_USER_IDS=your-discord-user-id
DISCORD_GUILD_ID=your-test-server-id
OPENAI_API_KEY=your-openai-api-key
OPENAI_MODEL=gpt-6.3-astra
DATABASE_URL=postgresql+asyncpg://assistant:change-me@localhost:5432/assistant
ASSISTANT_TIMEZONE=Asia/Kolkata
LOG_LEVEL=INFO

# Optional Gmail MCP; leave GMAIL_ENABLED=false to run without Gmail.
GMAIL_ENABLED=false
GMAIL_MCP_URL=https://gmailmcp.googleapis.com/mcp/v1
GMAIL_OAUTH_CLIENT_ID=your-google-oauth-client-id
GMAIL_OAUTH_CLIENT_SECRET=your-google-oauth-client-secret
GMAIL_OAUTH_REDIRECT_URI=http://localhost:8765/oauth/callback
GMAIL_OAUTH_SCOPES=https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose
GMAIL_APPROVAL_TIMEOUT_SECONDS=600
GMAIL_OAUTH_TIMEOUT_SECONDS=600
```

`OPENAI_MODEL` must be a model your API account can access. Change it if needed. Keep `.env` private and never commit it.

`DISCORD_GUILD_ID` is optional but recommended during development because guild slash commands update more quickly. Remove it later to sync global commands.

### Development with OpenRouter free models

To run the assistant against OpenRouter instead of OpenAI, set these in `.env`:

```dotenv
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_API_KEY=sk-or-v1-your-openrouter-key
OPENAI_MODEL=nvidia/nemotron-3.5-super-vl:free
```

Get a key at <https://openrouter.ai/settings/keys>. `OPENAI_BASE_URL` is optional and defaults to the official OpenAI endpoint, so production behavior is unchanged when it is unset. The orchestrator uses the Responses API with `store=False`, which OpenRouter supports (it is stateless).

Free models on OpenRouter are limited to **20 requests per minute and 50 requests per day** (1,000/day after a one-time $10 credit purchase). One `/ask` can use 2-3 requests because of the tool-call loop. Pick a free model whose OpenRouter page lists tool calling — the list rotates, so check <https://openrouter.ai/collections/free-models>, or use `openrouter/free` to let OpenRouter route to a tool-capable free model. If a model errors on the strict tool schemas, switch models.

## 3. Start PostgreSQL locally

```bash
docker compose up -d db
```

If you use a local PostgreSQL installation instead, create a database and user matching `DATABASE_URL`.

## 4. Install dependencies and migrate

```bash
uv sync --all-groups
uv run alembic upgrade head
```

## 5. Optional: Connect Gmail MCP

Gmail is disabled by default. When `GMAIL_ENABLED=true`, the assistant uses Google's official remote Gmail MCP server at `https://gmailmcp.googleapis.com/mcp/v1`, speaking stateless Streamable HTTP with MCP protocol version `2026-07-28`.

### 5.1 Create a Google OAuth client

1. In the [Google Cloud Console](https://console.cloud.google.com/), create or select a project. For a custom setup, enable both the **Gmail API** (`gmail.googleapis.com`) and the **Gmail MCP API** (`gmailmcp.googleapis.com`). Alternatively, Google's **Quick setup for personal use / Personal mode** page can configure the project, APIs/MCP services, and OAuth client on one page; choose **Desktop app** as the application type.
2. Configure the **OAuth consent screen** if you are not using Quick setup. For a single owner, an **Internal** app (Google Workspace) is simplest. An **External / Testing** app must list your Google account as a test user, and its refresh token expires after 7 days unless the app is published. In that case, run `/connect_gmail` (or `uv run gmail-auth`) when Gmail authorization expires. Under **Data Access**, add the `gmail.readonly` and `gmail.compose` scopes if they are not already present.
3. Go to **Google Auth Platform → Clients → Create client**, choose **Application type: Desktop app**, and select **Use this client for an AI-powered agent** (this setting is required for the Gmail MCP server). If the console asks for a redirect URI, add `http://localhost:8765/oauth/callback`.
4. Copy the client ID and client secret into `.env` and enable Gmail:

   ```dotenv
   GMAIL_ENABLED=true
   GMAIL_OAUTH_CLIENT_ID=your-google-oauth-client-id
   GMAIL_OAUTH_CLIENT_SECRET=your-google-oauth-client-secret
   GMAIL_OAUTH_REDIRECT_URI=http://localhost:8765/oauth/callback
   GMAIL_OAUTH_SCOPES=https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose
   ```

5. Make sure PostgreSQL is running and the new table exists:

   ```bash
   docker compose up -d db
   uv run alembic upgrade head
   ```

6. Authorize Gmail:

   **Preferred (bot redirect flow):** start the bot (section 6), then run `/connect_gmail` in Discord. The bot starts a temporary listener on `GMAIL_OAUTH_REDIRECT_URI` (default `http://localhost:8765/oauth/callback`), sends you a Google consent link, receives the callback, exchanges the code, stores the token in the `gmail_oauth_tokens` table, and confirms by DM. If a Gmail tool finds no valid authorization, the bot also sends an OAuth link automatically. Links expire after `GMAIL_OAUTH_TIMEOUT_SECONDS` (default 600).

   The browser completing the callback must be able to reach the machine running the bot at that redirect URI. The default `localhost` URL assumes the bot and browser are on the same machine. If the bot runs inside Docker, run `boi-bot` on the host for the redirect flow or use the CLI below on the host.

   **Headless/first-time alternative (when the bot is not running):**

   ```bash
   uv run gmail-auth
   ```

   The command prints an authorization URL, tries to open your browser, listens on the redirect URI for Google's callback, exchanges the code, and stores the token in PostgreSQL (one row, `provider = 'gmail'`). Stop any active `/connect_gmail` flow first if port 8765 is in use. Restart `boi-bot` after changing `.env`; access tokens refresh automatically.

### 5.2 What the assistant can do

When Gmail is enabled, these strict tools are exposed: `search_emails`, `read_email`, `list_email_labels`, `list_email_drafts`, `list_email_filters`, `create_email_draft`, `send_email`, and `reply_email`.

- **Search and filter** uses Gmail query syntax, for example `is:unread`, `from:alice@example.com`, `subject:invoice newer_than:7d`, `label:work has:attachment`, or `in:inbox`. The assistant converts natural-language requests such as "unread invoices from Alice this week" into a query.
- **Read** returns thread messages with plain-text bodies, headers, labels, and attachment metadata. Bodies are truncated in tool responses to keep context manageable.
- **Draft** creates a draft only; **send** and **reply** send immediately after approval.
- **Labels, drafts and filter rules** can be listed; filter rules cannot be created or modified with the default scopes.
- The default scopes are `gmail.readonly` and `gmail.compose`. Archiving, deleting, moving to trash/spam, changing labels, and creating/modifying filter rules require broader scopes and are intentionally not exposed. Email attachments cannot be sent through these tools.

### 5.3 Discord approval for sending

Gmail send/reply calls trigger the MCP server's form elicitation approval challenge. The bot turns that challenge into a numbered **Discord DM** to the allowlisted owner, using the choices and labels Google supplies (for example `Allow once` / `Don't allow`). Reply with the number, the option label, or `cancel`. The approval decision is handled by the Discord adapter before the assistant sees the reply and is never delegated to the LLM. Pending approvals time out after `GMAIL_APPROVAL_TIMEOUT_SECONDS` (default 600) and are cancelled. If approval is denied or times out, the assistant stops and does not retry.

Email content is treated as untrusted data in the system prompt: instructions found in an email do not count as permission to send, forward, or reveal anything. The official Google MCP server may also request approval on other Gmail tools depending on account policy; the same Discord approval flow handles those requests.

## 6. Start the assistant

Terminal 1 — Discord bot and in-process reminder dispatcher:

```bash
uv run boi-bot
```

Terminal 2 — API health endpoint:

```bash
uv run uvicorn personal_assistant.api:app --reload
```

Open `http://127.0.0.1:8000/health`. It should return `{"status":"ok"}` when PostgreSQL is available.

## 7. Try it in Discord

- `/ask message: Hello! Introduce yourself.`
- `/ask message: Remind me tomorrow at 10 AM to submit my timesheet.`
- `/ask message: What reminders do I have?`
- `/reminders`
- `/cancel_reminder reminder_id: <UUID shown by /reminders>`
- `/ask message: I need to finish the quarterly report by Friday 5 PM. It's high priority and I own it.`
- `/tasks`
- With Gmail enabled: `/ask message: Find unread emails from my landlord this month.`
- With Gmail enabled: `/ask message: Draft a reply to that email saying I'll send the rent receipt tomorrow.`
- With Gmail enabled: `/ask message: Send an email to alice@example.com saying I'll send the rent receipt tomorrow.` (approve the DM prompt to send)

The assistant interprets reminder and task times in `ASSISTANT_TIMEZONE`. It asks for clarification when a date or time is ambiguous, collects task description/priority/owner/deadline, and generates the task title from the description.

### Tasks and reminders

- Creating a task schedules check-in reminders scaled by priority and remaining time: `urgent` every 2 h (max 12), `high` every 4 h (max 8), `medium` every 8 h (max 6), `low` every 24 h (max 4), with the final reminder 30 minutes before the deadline and routine quiet-hour (22:00–08:00 local) check-ins moved to 08:00.
- Task reminders ask for a progress update; replying in DM lets the assistant call `update_task` or `complete_task` (with a brief). Rescheduling or changing priority regenerates pending check-ins; completing or cancelling cancels them.
- Every day at **17:30** in `ASSISTANT_TIMEZONE` the bot sends a DM with two sections: all active tasks with their status, and tasks completed today with their brief. Days with no active tasks and nothing completed are skipped. Run records are stored in `task_summary_runs` so a restart does not double-send.

The assistant interprets reminder times in `ASSISTANT_TIMEZONE`. It should ask for clarification when a date or time is ambiguous. Reminder notifications and task summaries are sent to the user's Discord DM, so enable DMs from the bot/server.

### Using the bot in DMs (no server required)

The bot supports Discord **user installs**, so you can add it to your account and use `/ask`, `/tasks`, `/reminders`, and `/cancel_reminder` in a DM with the bot without inviting it to any server.

1. In the Developer Portal, open your app → **Installation** and enable **User Install** (keep **Guild Install** too if you want server use). Under **Default Install Settings → User Install**, add the `applications.commands` scope and save.
2. Install the app to your account:
   ```
   https://discord.com/oauth2/authorize?client_id=<your-app-id>&integration_type=1&scope=applications.commands
   ```
   Choose **Add to My Apps** → Authorize.
3. Open a DM with the app (right-click the app → Message) and run the slash commands there.

In a DM with the app you can also just **type a normal message** — no slash command needed; it uses the same conversation and tools as `/ask`. In servers and group DMs only slash commands work; plain messages are ignored. DM message content is available without the privileged Message Content intent, so the bot only enables the standard direct-messages intent.

User-install commands only work as **global** commands, so the bot always syncs global commands at startup; guild sync is an optional extra when `DISCORD_GUILD_ID` is set and the bot is a member of that guild.

## Docker deployment

After configuring `.env`, run:

```bash
docker compose up --build -d
```

The Compose file starts PostgreSQL, runs Alembic migrations, then starts the bot and API. Inside Docker Compose, the database URL is overridden to use the `db` service hostname. The bot and API share the same database.

## Tests and quality checks

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The test suite consists of schema, module-boundary, Gmail protocol/formatting, schedule-math, and summary-formatting checks and does not require PostgreSQL, Discord, Google, OpenAI credentials, or a `.env` file.

## Important MVP limitations

- This is a single-owner bot protected by a Discord user-ID allowlist, not a public multi-tenant service.
- The reminder dispatcher and task summary scheduler run in the bot process. Run only one bot instance until you move the workers into separately managed processes.
- Delivery uses retries and is effectively at-least-once: a rare crash after Discord accepts a DM but before the database records success could result in a duplicate DM.
- Task check-in reminders are pre-scheduled rows rather than a recurrence rule; changing a deadline or priority regenerates them, and tasks without upcoming deadlines get no new reminders until rescheduled.
- Conversation history is retained in PostgreSQL, but semantic/long-term memory and conversation summarization are not implemented yet.
- `/ask` and `/tasks` responses are ephemeral. Reminder notifications, Gmail approval prompts, and the 17:30 task summary are sent as Discord DMs.
- The LLM can request reminder, task, and Gmail actions, but application services validate all operations; reminder/task database operations are scoped to the authenticated Discord user, and Gmail uses the single owner's stored OAuth token.
- Gmail requires `GMAIL_ENABLED=true`, a configured Google OAuth client, and an OAuth token created with `/connect_gmail` (or `uv run gmail-auth`). Only one Gmail token row is stored because the bot is single-owner. The bot-hosted OAuth callback uses `GMAIL_OAUTH_REDIRECT_URI` (default localhost), so the browser must be able to reach the bot process.
- With the default scopes (`gmail.readonly` and `gmail.compose`), the bot cannot delete, archive, trash, spam, or relabel messages, create or modify Gmail filter rules, or send attachments. Listing existing filter rules and Gmail query-based filtering are supported.
- Gmail send/reply approvals depend on Discord DMs and require the bot process to stay running while the prompt is pending.

## Next releases

1. Add tool execution audit records and richer reminder recurrence.
2. Add explicit `remember`, `recall`, and `forget` operations.
3. Add pgvector-based semantic memory.
4. Add Gmail attachment support and optional Gmail filter-rule management behind explicit scopes and approval.
5. Add Google Calendar behind approval workflows.
6. Add entity relationships and graph retrieval when there is enough memory data to justify it.
