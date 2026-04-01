# Disco Bot

A Slack bot where six randomly assigned *Disco Elysium* skill actors respond to your messages as inner voices. An adaptive coordinator LLM decides which actors respond, in what order, and whether they react to each other.

## How it works

- Each Slack user is assigned 6 skill actors on their first message, weighted by how much dialogue that actor has in the game. Assignment is persisted across restarts.
- When you post a message, a coordinator LLM adaptively decides which actor(s) respond — up to 3 responses per message, with up to 2 actor-to-actor reactions.
- Each actor responds sequentially using their own system prompt (generated from their full in-game dialogue corpus) with full conversation context.
- Responses appear in Slack under the actor's name with a unique emoji.

## Prerequisites

- Python 3.10+
- [pipenv](https://pipenv.pypa.io/)
- An [Anthropic API key](https://console.anthropic.com/)
- A Slack workspace where you can install apps

## Setup

### 1. Install dependencies

```bash
pipenv install
```

### 2. Create the Slack app

1. Go to [api.slack.com/apps](https://api.slack.com/apps) → **Create New App** → **From a manifest**
2. Select your workspace and paste the contents of `slack_manifest.yaml`
3. Click through to **Create**

### 3. Get your tokens

**Bot Token (`xoxb-`)**
- Left sidebar → **OAuth & Permissions** → **Install to Workspace**
- Copy the **Bot User OAuth Token**

**App Token (`xapp-`)**
- Left sidebar → **Settings → Basic Information** → **App-Level Tokens** → **Generate Token and Scopes**
- Name it anything, add scope `connections:write`, click **Generate**
- Copy the `xapp-` token

### 4. Set environment variables

Copy `.env.example` to `.env` and fill in your tokens:

```bash
cp .env.example .env
```

```ini
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
ANTHROPIC_API_KEY=...

# Optional: set to "true" to make actor responses only visible to the user being addressed
DISCO_EPHEMERAL=false
```

### 5. Generate actor system prompts (if not already done)

```bash
pipenv run python generate_actors.py
```

This queries `disco.db`, sends each actor's full dialogue corpus to Claude, and writes a system prompt to `actors/<Actor>.md`. Skips actors that already have a file. Use `--force` to regenerate.

### 6. Run the bot

```bash
pipenv run python disco_bot.py
```

Invite the bot to a channel (`/invite @Disco`) and start talking.

## Files

```
disco/
├── disco.db                  # Disco Elysium game database (SQLite)
├── generate_actors.py        # Generates actor system prompt .md files
├── disco_bot.py              # Slack bot
├── slack_manifest.yaml       # Slack app manifest
├── user_state.json           # Auto-created: persisted user → actor assignments
├── Pipfile
└── actors/
    ├── Authority.md
    ├── Composure.md
    ├── ... (28 total)
    └── images/
        ├── Authority.webp
        └── ... (24 portraits)
```

## Re-rolling actors

To reset a user's actor assignment, remove their entry from `user_state.json`. They'll get a new set of 6 on their next message.
