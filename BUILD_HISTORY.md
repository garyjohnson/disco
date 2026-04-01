# Disco Bot — Build History

This document records the full design conversation and build session for the Disco Elysium skill actor Slack bot.

---

## Session 1 — Exploring the Database

**Q: What is the disco.db file?**

It's a SQLite database (~40MB) containing the full dialogue and game data from *Disco Elysium*. Tables:

| Table | Rows | Description |
|---|---|---|
| `actors` | 421 | Characters (e.g. Kim Kitsuragi, Cuno, Evrart Claire) |
| `dialogues` | 1,428 | Conversation containers / quests |
| `dentries` | 77,290 | Individual dialogue lines/nodes |
| `checks` | — | Skill checks |
| `variables` | — | Game state variables |
| `alternates` | — | Alternate dialogue options |
| `modifiers` | — | Dialogue modifiers |

Database last modified: March 29, 2021 (per `meta` table).

---

## Session 2 — Identifying Skill Actors

**Q: List all actors from skill trees, grouped by tree.**

Skill actors occupy IDs 389–420. Four tree roots (417–420) have zero dialogue lines. The 24 named skills:

### Intellect (id 419) — *Your capacity to reason*
| id | Skill |
|----|-------|
| 389 | Conceptualization |
| 390 | Logic |
| 391 | Encyclopedia |
| 392 | Rhetoric |
| 393 | Drama |
| 394 | Visual Calculus |

### Psyche (id 417) — *Your power to influence yourself and others*
| id | Skill |
|----|-------|
| 395 | Empathy |
| 396 | Inland Empire |
| 397 | Volition |
| 398 | Authority |
| 399 | Suggestion |
| 400 | Esprit de Corps |

### Fysique (id 420) — *How well your body is built*
| id | Skill |
|----|-------|
| 401 | Endurance |
| 402 | Physical Instrument |
| 403 | Shivers |
| 404 | Pain Threshold |
| 405 | Electrochemistry |
| 406 | Half Light |

### Motorics (id 418) — *How well you move your body*
| id | Skill |
|----|-------|
| 407 | Hand/Eye Coordination |
| 408 | Reaction Speed |
| 409 | Savoir Faire |
| 410 | Interfacing |
| 411 | Composure |
| 412 | Perception |
| 413 | Perception (Smell) |
| 414 | Perception (Hearing) |
| 415 | Perception (Taste) |
| 416 | Perception (Sight) |

**Q: Do all of these have a unique voice / personality?**

Yes — all 24 named skill actors have distinct voices. Line counts:

| Skill | Lines |
|---|---|
| Empathy | 1,043 |
| Rhetoric | 1,021 |
| Logic | 1,017 |
| Inland Empire | 915 |
| Electrochemistry | 631 |
| Shivers | 590 |
| Esprit de Corps | 562 |
| Volition | 555 |
| Authority | 548 |
| Half Light | 546 |
| Endurance | 442 |
| Visual Calculus | 446 |
| Reaction Speed | 471 |
| Composure | 491 |
| Savoir Faire | 455 |
| Interfacing | 438 |
| Physical Instrument | 413 |
| Drama | 506 |
| Suggestion | 503 |
| Conceptualization | 677 |
| Encyclopedia | 652 |
| Hand/Eye Coordination | 209 |
| Perception (Sight) | 290 |
| Pain Threshold | 286 |
| Perception (Hearing) | 215 |
| Perception (Smell) | 109 |
| Perception | 20 |
| Perception (Taste) | 7 |

Notable voices from sampling:
- **Inland Empire**: dreamlike, fractured imagery, mystical certainty
- **Half Light**: paranoid, aggressive, ALL CAPS, Greek phrases, catastrophizes
- **Conceptualization**: enthusiastic, art-brained, excited about *legend* and vibes
- **Logic**: analytical and smug
- **Empathy**: emotionally perceptive and warm

The four tree root actors (Intellect, Psyche, Fysique, Motorics) have zero dialogue lines — purely structural.

---

## Session 3 — generate_actors.py

**Task:** Script that enumerates skill actors, launches independent subprocesses per actor, extracts all dialogue, and builds `<actor>.md` files with LLM impersonation instructions.

### Design decisions (via /grill-me)

| Decision | Choice | Reasoning |
|---|---|---|
| Language | Python | Clean subprocess management, sqlite3 built-in |
| LLM invocation | `claude -p` (CLI, one-shot) | No API key management, already available |
| Concurrency | 6 simultaneous subprocesses | Balances speed vs. API rate limits |
| Output format | System prompt style `.md` | Character overview, voice/tone, perspective, limits, example lines |
| Output location | `actors/` subdirectory | Co-located with database |
| Actor scope | All 24 named skills (ids 389–416) | Including thin Perception sub-senses |
| Idempotent | Yes, skip existing; `--force` to regenerate | Safe re-runs |
| Dialogue sent | All lines (not sampled) | Faithful impersonation from full corpus |
| Line count | Captured as metadata header + LLM context | `actor_count/total_count` |

### Output format per `.md` file

```
<!-- Actor Name | count/total lines -->

![Actor Name](images/Slug.webp)

# [Actor] — LLM System Prompt

1. Character Overview
2. Voice & Tone
3. Perspective & Obsessions
4. Boundaries & Limits
5. Example Lines (8–10 verbatim)
```

**File:** `generate_actors.py`

---

## Session 4 — Portrait Images

**Task:** Download profile images for each skill actor from the game wiki into `actors/images/`.

- Source: `discoelysium.fandom.com` wiki, `og:image` metadata per skill page
- CDN: `static.wikia.nocookie.net` (Fandom)
- Format: `.webp` (served as WebP despite `.png` URLs)
- All 24 portraits downloaded successfully (~162KB–332KB each)
- Perception sub-senses (Smell/Hearing/Taste/Sight) share `Perception.webp` — no dedicated portraits exist in the game

---

## Session 5 — Image References in MD Files

**Task:** Insert relative image references into the generated `.md` files.

- Inserted as `![Slug](images/Slug.webp)` after the `<!-- -->` metadata comment line
- All 28 `.md` files updated (24 skills + 4 Perception variants)
- Perception sub-senses point to `images/Perception.webp`

---

## Session 6 — disco_bot.py (Slack Bot)

**Task:** Slack bot where 6 randomly assigned skill actors respond to users in a channel, with adaptive coordinator orchestration.

### Design decisions (via /grill-me)

| Decision | Choice | Reasoning |
|---|---|---|
| Slack connection | Socket Mode | No public URL needed, easier local dev |
| Actor selection | 6 per user, weighted random by dialogue count | More prominent skills more likely to appear |
| Actor persistence | Per-user JSON file (`user_state.json`) | Consistent "room" across restarts |
| Actor assignment trigger | On first message (lazy) | No onboarding friction |
| Conversation history | Last 10 messages per channel | Context for actor-to-actor dynamics |
| Coordinator type | Adaptive LLM (re-evaluates after each response) | Organic, context-aware sequencing |
| Coordinator context | Full turn so far | Needs whole picture to decide if done |
| Coordinator output | `{"respond": true, "actor": "...", "reacting_to": "..."}` or `{"respond": false}` | Simple structured JSON |
| Actor response context | Full history + all prior responses this turn | They're in the same room |
| Response sequencing | Sequential (each actor sees prior responses) | Actor-to-actor reactions require reading prior output |
| Model | `claude-sonnet-4-6` for both coordinator and actors | Same quality throughout |
| Deployment | Local Python script via `pipenv` | Start simple |

### Constraints enforced
- Max **3 actor responses** per human message
- Max **2 actor-to-actor reactions** per human message (if limit hit, demoted to human-directed)
- If coordinator returns invalid/off-roster actor, turn ends

### Architecture

```
Human message (Slack)
  └─ get_or_assign_actors(user_id)       # load or create 6-actor roster
  └─ Adaptive loop (max 3 iterations):
       ├─ coordinator_decide()            # LLM → {"respond": bool, "actor": ..., "reacting_to": ...}
       ├─ actor_respond()                 # LLM with actor's .md system prompt + full context
       └─ chat_postMessage()              # post to Slack as actor (username + emoji override)
  └─ append_history()                     # commit full turn to channel history
```

### Slack app requirements
- **Socket Mode** enabled (generates `xapp-` token)
- Bot Token Scopes: `chat:write`, `chat:write.customize`, `users:read`
- Event subscription: `message.channels`

### Running

```bash
export SLACK_BOT_TOKEN=xoxb-...
export SLACK_APP_TOKEN=xapp-...
export ANTHROPIC_API_KEY=...
pipenv run python disco_bot.py
```

### Files produced

```
disco/
├── disco.db                  # source game database
├── generate_actors.py        # generates actor .md system prompts
├── disco_bot.py              # Slack bot
├── user_state.json           # persisted user → actor assignments (auto-created)
├── Pipfile
├── actors/
│   ├── Authority.md
│   ├── Composure.md
│   ├── ... (28 total)
│   └── images/
│       ├── Authority.webp
│       ├── Composure.webp
│       └── ... (24 total)
```
