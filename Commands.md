# Command Reference

Quick reference for every command used to set up, run, test, and operate the assistant.
For the full walkthrough and limitations, see [`README.md`](README.md); for module conventions, see [`AGENTS.md`](AGENTS.md).

All `uv` and `alembic` commands assume you are in the repository root.

## 1. First-time setup

Run these in order.

| Command | What it does |
| --- | --- |
| `cp .env.example .env` | Create your local config file, then fill in the values (see `.env.example`). Never commit `.env`. |
| `uv sync --all-groups` | Install runtime and dev dependencies into `.venv`. |
| `docker compose up -d db` | Start PostgreSQL in the background. Skip if you use a local PostgreSQL matching `DATABASE_URL`. |
| `uv run alembic upgrade head` | Apply all database migrations. |
| `uv run gmail-auth` | Optional headless Gmail authorization after setting `GMAIL_ENABLED=true` and the Google OAuth client values in `.env`. Normally use `/connect_gmail` in Discord instead. Run migrations first; tokens are stored in PostgreSQL. |

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), PostgreSQL 16+ (or Docker), a Discord bot application, and an OpenAI API key (or an OpenRouter key for development). Gmail is optional and additionally requires a Google Cloud project and OAuth Desktop-app client.

## 2. Run locally

Run the two processes in separate terminals.

| Command | What it does |
| --- | --- |
| `uv run boi-bot` | Start the Discord bot, the in-process reminder dispatcher, and the 17:30 task summary scheduler. Run only **one** instance per database. |
| `uv run uvicorn personal_assistant.api:app --reload` | Start the FastAPI app with auto-reload. |
| `curl http://127.0.0.1:8000/health` | Check API + database health. Returns `{"status":"ok"}` or HTTP 503 if PostgreSQL is unavailable. |

`boi-bot` refuses to start if `DISCORD_BOT_TOKEN`, `DISCORD_ALLOWED_USER_IDS`, or `OPENAI_API_KEY` is empty. When `GMAIL_ENABLED=true`, it also requires `GMAIL_OAUTH_CLIENT_ID` and `GMAIL_OAUTH_CLIENT_SECRET`; if the token is missing, the bot sends an OAuth link when Gmail is needed, or you can run `/connect_gmail`.

## 3. Docker Compose

The Compose stack runs `db`, then `migrate` (Alembic, exits), then `bot` and `api`.

| Command | What it does |
| --- | --- |
| `docker compose up --build -d` | Build images and start the full stack in the background. |
| `docker compose up -d db` | Start only PostgreSQL (for local bot/API development). |
| `docker compose ps` | Show service status. |
| `docker compose logs -f bot` | Follow bot logs. Also works with `api`, `db`, `migrate`. |
| `docker compose down` | Stop and remove containers; keeps the database volume. |
| `docker compose down -v` | ⚠️ Stop and remove containers **and delete the database volume**. |
| `docker compose run --rm migrate` | Re-run migrations inside a one-off `migrate` container. |
| `docker compose exec bot uv run alembic upgrade head` | Run Alembic inside the running bot container. |

## 4. Database and Alembic

All Alembic commands read `DATABASE_URL` via `src/personal_assistant/config.py` (from `.env`).

| Command | What it does |
| --- | --- |
| `uv run alembic upgrade head` | Apply pending migrations. |
| `uv run alembic current` | Show the revision the database is on. |
| `uv run alembic history` | List migration revisions. |
| `uv run alembic downgrade -1` | Revert the most recent migration. |
| `uv run alembic revision --autogenerate -m "description"` | Generate a new migration from model changes. Models are registered in `migrations/env.py`. |

## 5. Tests and code quality

Tests are pure schema, boundary, Gmail protocol/formatting, schedule-math, and summary-formatting checks and need no `.env`, database, Discord, Google, or OpenAI credentials.

| Command | What it does |
| --- | --- |
| `uv run pytest` | Run the full test suite. |
| `uv run pytest tests/test_agent_schemas.py::test_tool_schemas_are_strict` | Run one test. |
| `uv run ruff check .` | Lint (line length 100, Python 3.12 target). |
| `uv run ruff check --fix .` | Lint and auto-fix safe issues. |
| `uv run ruff format --check .` | Check formatting without changing files. |
| `uv run ruff format .` | Format files in place. |

## 6. Discord slash commands

All commands are restricted to user IDs in `DISCORD_ALLOWED_USER_IDS`; unauthorized users get an ephemeral error. The database user ID always comes from the Discord interaction, never from the model.

| Command | What it does |
| --- | --- |
| `/ask message:<text>` | Chat with the assistant. It can create, list, and cancel reminders and create, list, update, and complete tasks via tool calls, and asks for clarification when a date/time is ambiguous. For tasks it collects description, priority, owner, and deadline, generates the title from the description, and schedules priority/deadline-based check-in reminders. With Gmail enabled, it can also search/filter, read, list labels/drafts/filters, create drafts, and send or reply after approval. If Gmail authorization is missing, an OAuth login link is sent automatically. Reply is ephemeral and truncated to 1900 characters. |
| `/connect_gmail` | Send a Google OAuth link for connecting Gmail. The bot hosts the localhost callback temporarily, stores the token, and confirms by DM when authorization completes. |
| `/tasks` | Show your active tasks and tasks completed today (the same two-section view as the 17:30 summary). |
| `/reminders` | List your pending reminders (UUID, title, local time in `ASSISTANT_TIMEZONE`). |
| `/cancel_reminder reminder_id:<uuid>` | Cancel one of your pending reminders by the UUID shown by `/reminders`. |

Reminder notifications and task summaries are sent as Discord DMs. Enable **Allow direct messages from server members** (or open a DM with the bot once) so delivery succeeds.

**Tasks:** creating a task schedules check-in reminders based on priority and deadline (urgent every 2 h / max 12, high every 4 h / max 8, medium every 8 h / max 6, low every 24 h / max 4; last reminder 30 minutes before the deadline; quiet-hour check-ins move to 08:00 local). Replying to a check-in lets the assistant update or complete the task. At **17:30** in `ASSISTANT_TIMEZONE` the bot DMs a two-section summary (active tasks with status + tasks completed today with brief); it is skipped on days with no tasks. `/tasks` shows the same summary on demand.

**DM-only use (no server needed):** the commands also support Discord user installs. Enable **User Install** with the `applications.commands` scope on the app's Installation page, then open:

```
https://discord.com/oauth2/authorize?client_id=1582755812894310402&integration_type=1&scope=applications.commands
```

Choose **Add to My Apps**, then DM the bot and use the commands there. In a DM you can also type plain messages to chat without a slash command; in servers and group DMs only slash commands are answered (plain messages there are ignored). Global command sync is required for DM/user-install use; guild sync is optional and skipped with a warning if the bot isn't in `DISCORD_GUILD_ID`.

## 7. Gmail MCP (optional)

Gmail is off unless `GMAIL_ENABLED=true`. It uses Google's official remote server `https://gmailmcp.googleapis.com/mcp/v1` with stateless Streamable HTTP and MCP protocol `2026-07-28`.

| Setup step | Details |
| --- | --- |
| Google Cloud | Enable the **Gmail API** and the **Gmail MCP API** (`gmailmcp.googleapis.com`), or use Google's Quick setup for personal use (choose **Desktop app**). For custom setup, configure the OAuth consent screen: Internal is simplest; External/Testing requires your account as a test user and refresh tokens expire after 7 days unless published. Add `gmail.readonly` and `gmail.compose` under **Data Access** if needed. |
| OAuth client | Create an OAuth client ID of type **Desktop app** and select **Use this client for an AI-powered agent** (required). Redirect URI: `http://localhost:8765/oauth/callback` (add it if the console asks). |
| `.env` | Set `GMAIL_ENABLED=true`, `GMAIL_OAUTH_CLIENT_ID`, `GMAIL_OAUTH_CLIENT_SECRET`, `GMAIL_OAUTH_REDIRECT_URI`, and optionally `GMAIL_OAUTH_SCOPES`, `GMAIL_APPROVAL_TIMEOUT_SECONDS`, and `GMAIL_OAUTH_TIMEOUT_SECONDS`. Restart the bot after changing `.env`. |
| Migrate | `uv run alembic upgrade head` creates `gmail_oauth_tokens`. |
| Authorize | Run `/connect_gmail` in Discord and click the Google link. The bot listens temporarily on `GMAIL_OAUTH_REDIRECT_URI` (default `http://localhost:8765/oauth/callback`), stores/refreshes tokens in PostgreSQL, and confirms by DM. If a Gmail tool sees missing/expired auth, the link is sent automatically. `uv run gmail-auth` remains available for headless authorization when the bot is not running. The browser must be able to reach the bot host at the redirect URI; with full Docker Compose, run the CLI on the host if the container callback is unreachable. |
| Smoke test | DM the bot: `Find unread emails from alice@example.com this week` or `/ask message: List my Gmail labels`. |
| Send approval | Sending or replying triggers a numbered Discord DM approval prompt. Reply with the number, option label, or `cancel`. Timeout defaults to 600 seconds. |

Default scopes: `https://www.googleapis.com/auth/gmail.readonly` and `https://www.googleapis.com/auth/gmail.compose`. Gmail tools: `search_emails`, `read_email`, `list_email_labels`, `list_email_drafts`, `list_email_filters`, `create_email_draft`, `send_email`, `reply_email`. Search accepts Gmail query syntax (`from:`, `subject:`, `is:unread`, `newer_than:7d`, `label:`, `has:attachment`, `in:inbox`, etc.). Archiving/deleting/relabeling, creating filter rules, and attachments are not exposed with the default scopes.

## 8. Development with OpenRouter free models

Uncomment/replace these in `.env`, then restart the bot:

```dotenv
OPENAI_BASE_URL=https://openrouter.ai/api/v1
OPENAI_API_KEY=sk-or-v1-your-openrouter-key
OPENAI_MODEL=nvidia/nemotron-3.5-super-vl:free
```

`OPENAI_BASE_URL` is optional; when unset, the official OpenAI endpoint is used. Free models are limited to 20 requests/minute and 50 requests/day (1,000/day after a one-time $10 credit purchase), and one `/ask` can consume 2-3 requests.

## 9. Troubleshooting

| Situation | What to do |
| --- | --- |
| Changed `.env` but behavior is unchanged | Restart the bot/API process. Settings and the DB engine are created at import time. |
| `RuntimeError: Set OPENAI_API_KEY` / `DISCORD_BOT_TOKEN` / `DISCORD_ALLOWED_USER_IDS` | Add the missing value to `.env`. |
| `RuntimeError: Set GMAIL_OAUTH_CLIENT_ID...` | Add the Google OAuth client ID/secret to `.env`, or set `GMAIL_ENABLED=false`. Restart the bot. |
| Gmail says it is not authenticated / authorization expired | Run `/connect_gmail` in Discord and complete the Google login (migrations must be applied first). External/Testing OAuth apps expire refresh tokens after 7 days unless published. You can also run `uv run gmail-auth` as a headless fallback. |
| `connect_gmail` or `gmail-auth` cannot bind port 8765, or the callback fails | Make sure nothing else is using the port and `GMAIL_OAUTH_REDIRECT_URI` is `http://localhost:8765/oauth/callback` (or another target registered for the client). The browser must be able to reach the bot host at that URL; default localhost assumes they are on the same machine. With full Docker Compose, run `gmail-auth` on the host if the container callback is unreachable. |
| Gmail approval DM never arrives | Enable Discord DMs from the bot/owner app, and check the bot is running and the owner is in `DISCORD_ALLOWED_USER_IDS`. Pending approvals time out after `GMAIL_APPROVAL_TIMEOUT_SECONDS`. |
| Gmail tool says client capabilities were rejected | The remote MCP server requires form elicitation support; ensure you are running this version of the bot and `GMAIL_MCP_URL` points to `https://gmailmcp.googleapis.com/mcp/v1`. |
| `/health` returns 503 | PostgreSQL is not reachable; check `docker compose ps` and `DATABASE_URL`. |
| Slash commands do not appear | Set `DISCORD_GUILD_ID` for faster guild sync, or re-invite the bot with the `applications.commands` scope. |
| Reminder DMs fail | Allow server DMs from members; failures retry with backoff up to 5 attempts. |
| A reminder is stuck after a crash | The dispatcher recovers stale `sending` claims after 5 minutes. |
| No 17:30 task summary | Check `ASSISTANT_TIMEZONE`, allow DMs, and ensure the bot process is running; the bot catches up if started after 17:30 and retries failed sends within 30 minutes. |
| Task check-in reminders missing after changing deadline/priority | Pending check-ins are regenerated on update; old reminders are cancelled and new ones scheduled from the new deadline/priority. |
