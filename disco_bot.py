#!/usr/bin/env python3
"""
Disco Elysium skill actor Slack bot.

Each Slack user gets 6 randomly assigned skill actors (weighted by dialogue
count). When they post a message, an adaptive coordinator LLM decides which
actor(s) respond, sequentially, with full context.

Constraints:
  - 1–3 actor responses per human message
  - Max 2 actor-to-actor reactions per turn
  - Each actor sees the full conversation history + all prior responses this turn

Required env vars:
  SLACK_BOT_TOKEN   xoxb-...
  SLACK_APP_TOKEN   xapp-...  (Socket Mode)
  ANTHROPIC_API_KEY
"""

import json
import logging
import os
import random
import re
import threading
from collections import deque
from pathlib import Path
from typing import Optional

import anthropic
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

load_dotenv()

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("disco")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ACTORS_DIR = Path(__file__).parent / "actors"
STATE_FILE = Path(__file__).parent / "user_state.json"
MODEL = "claude-opus-4-6"
ACTORS_PER_USER = 12
SECOND_RESPONSE_CHANCE = 1 / 6  # probability of allowing a second actor response
MAX_ACTOR_TO_ACTOR = 1
HISTORY_WINDOW = 10  # messages per channel kept in context
EPHEMERAL = os.environ.get("DISCO_EPHEMERAL", "").lower() in ("1", "true", "yes")

# ---------------------------------------------------------------------------
# Actor registry  (slug, display_name, dialogue_line_count)
# ---------------------------------------------------------------------------

ACTOR_REGISTRY = [
    ("Conceptualization",  "Conceptualization",    677),
    ("Logic",              "Logic",                1017),
    ("Encyclopedia",       "Encyclopedia",          652),
    ("Rhetoric",           "Rhetoric",             1021),
    ("Drama",              "Drama",                 506),
    ("Visual_Calculus",    "Visual Calculus",       446),
    ("Empathy",            "Empathy",              1043),
    ("Inland_Empire",      "Inland Empire",         915),
    ("Volition",           "Volition",              555),
    ("Authority",          "Authority",             548),
    ("Suggestion",         "Suggestion",            503),
    ("Esprit_de_Corps",    "Esprit de Corps",       562),
    ("Endurance",          "Endurance",             442),
    ("Physical_Instrument","Physical Instrument",   413),
    ("Shivers",            "Shivers",               590),
    ("Pain_Threshold",     "Pain Threshold",        286),
    ("Electrochemistry",   "Electrochemistry",      631),
    ("Half_Light",         "Half Light",            546),
    ("HandEye_Coordination","Hand/Eye Coordination",209),
    ("Reaction_Speed",     "Reaction Speed",        471),
    ("Savoir_Faire",       "Savoir Faire",          455),
    ("Interfacing",        "Interfacing",           438),
    ("Composure",          "Composure",             491),
    ("Perception",         "Perception",             20),
]

ACTOR_BY_SLUG = {slug: (display, count) for slug, display, count in ACTOR_REGISTRY}
ACTOR_BY_DISPLAY = {display: slug for slug, display, _ in ACTOR_REGISTRY}

# One emoji per actor for Slack icon
_GITHUB_RAW = "https://raw.githubusercontent.com/garyjohnson/disco/main/actors/images"

ACTOR_ICON_URL = {slug: f"{_GITHUB_RAW}/{slug}.webp" for slug, _, _ in ACTOR_REGISTRY}

# ---------------------------------------------------------------------------
# System prompt loader
# ---------------------------------------------------------------------------

_prompt_cache: dict[str, str] = {}

def load_system_prompt(slug: str) -> str:
    if slug in _prompt_cache:
        return _prompt_cache[slug]
    md_path = ACTORS_DIR / f"{slug}.md"
    content = md_path.read_text()
    # Strip the metadata comment and image reference — not useful for the LLM
    content = re.sub(r"^<!--.*?-->\s*", "", content, flags=re.DOTALL)
    content = re.sub(r"!\[.*?\]\(.*?\)\s*", "", content)
    _prompt_cache[slug] = content.strip()
    return _prompt_cache[slug]

# ---------------------------------------------------------------------------
# State persistence  (user_id → list of actor slugs)
# ---------------------------------------------------------------------------

_state_lock = threading.Lock()

def _load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}

def _save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2))

def get_or_assign_actors(user_id: str) -> list[str]:
    """Return the 6 actors assigned to this user, assigning them if needed."""
    with _state_lock:
        state = _load_state()
        if user_id not in state:
            weights = [count for _, _, count in ACTOR_REGISTRY]
            chosen = random.choices(ACTOR_REGISTRY, weights=weights, k=ACTORS_PER_USER * 3)
            # deduplicate while preserving weighted selection feel
            seen, slugs = set(), []
            for slug, _, _ in chosen:
                if slug not in seen:
                    seen.add(slug)
                    slugs.append(slug)
                if len(slugs) == ACTORS_PER_USER:
                    break
            state[user_id] = slugs
            _save_state(state)
        return state[user_id]

# ---------------------------------------------------------------------------
# Conversation history  (channel_id → deque of message dicts)
# ---------------------------------------------------------------------------

_history: dict[str, deque] = {}
_history_lock = threading.Lock()

def get_history(channel_id: str) -> list[dict]:
    with _history_lock:
        return list(_history.get(channel_id, deque()))

def append_history(channel_id: str, entry: dict) -> None:
    with _history_lock:
        if channel_id not in _history:
            _history[channel_id] = deque(maxlen=HISTORY_WINDOW)
        _history[channel_id].append(entry)

def format_history_for_prompt(history: list[dict], turn_responses: list[dict]) -> str:
    """Render history + current turn into a readable conversation block."""
    lines = []
    for h in history:
        prefix = f"[{h['name']}]" if h["type"] == "actor" else f"[Human: {h['name']}]"
        lines.append(f"{prefix} {h['text']}")
    if turn_responses:
        lines.append("--- current turn so far ---")
        for r in turn_responses:
            lines.append(f"[{r['actor_display']}] {r['text']}")
    return "\n".join(lines) if lines else "(no prior conversation)"

# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------

COORDINATOR_SYSTEM = """You are the coordinator for a Disco Elysium roleplay experience in a Slack channel.

A human has sent a message, and a set of skill actors (inner voices from Disco Elysium) may respond.
Your job is to decide, one step at a time, whether another actor should speak — and if so, which one.

Rules:
- Almost always only 1 actor responds. A second response should be rare — only if an actor is cutting in to directly challenge or contradict the first. When in doubt, stop at 1. Hard limit: {max_total}.
- At most {max_a2a} actor-to-actor reaction per turn. These are rare — most turns have zero. Only allow one if a previous actor said something that is genuinely wrong, overreaching, or squarely in a rival skill's domain.
- Responses so far this turn: {{responses_so_far}}
- Actor-to-actor reactions so far this turn: {{a2a_so_far}}

The available actor slugs for this user:
{{actor_list}}

Given the conversation history and turn so far, decide if another actor should respond.
Respond with ONLY valid JSON, no prose.
Use the actor's slug exactly as listed above.

If another actor should respond:
{{"respond": true, "actor": "<slug>", "reacting_to": "<slug of actor they react to, or null if responding to the human>"}}

If the turn is complete:
{{"respond": false}}
""".format(max_total=2, max_a2a=MAX_ACTOR_TO_ACTOR)

def coordinator_decide(
    client: anthropic.Anthropic,
    actor_slugs: list[str],
    history: list[dict],
    turn_responses: list[dict],
    a2a_count: int,
    human_text: str,
) -> dict:
    """Ask the coordinator LLM whether (and who) should respond next."""
    system = (
        COORDINATOR_SYSTEM
        .replace("{{responses_so_far}}", str(len(turn_responses)))
        .replace("{{a2a_so_far}}", str(a2a_count))
        .replace("{{actor_list}}", "\n".join(f"- {s}" for s in actor_slugs))
    )
    conversation = format_history_for_prompt(history, turn_responses)
    user_msg = f"Conversation so far:\n{conversation}\n\nThe human just said: \"{human_text}\"\n\nShould another actor respond?"

    tools = [
        {
            "name": "next_actor",
            "description": "Signal which actor should speak next, or that the turn is complete.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "respond": {
                        "type": "boolean",
                        "description": "True if another actor should respond, false if the turn is complete.",
                    },
                    "actor": {
                        "type": "string",
                        "enum": actor_slugs,
                        "description": "Slug of the actor to respond. Required when respond is true.",
                    },
                    "reacting_to": {
                        "type": ["string", "null"],
                        "enum": actor_slugs + [None],
                        "description": "Slug of the actor being reacted to, or null if responding to the human.",
                    },
                },
                "required": ["respond"],
            },
        }
    ]

    resp = client.messages.create(
        model=MODEL,
        max_tokens=200,
        system=system,
        tools=tools,
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": user_msg}],
    )

    for block in resp.content:
        if block.type == "tool_use" and block.name == "next_actor":
            return block.input

    return {"respond": False}

# ---------------------------------------------------------------------------
# Actor response
# ---------------------------------------------------------------------------

def actor_respond(
    client: anthropic.Anthropic,
    slug: str,
    history: list[dict],
    turn_responses: list[dict],
    reacting_to: Optional[str],
    human_name: str,
    human_text: str,
) -> str:
    """Generate a response from the given actor."""
    system_prompt = load_system_prompt(slug)
    display = ACTOR_BY_SLUG[slug][0]

    conversation = format_history_for_prompt(history, turn_responses)

    harry_note = (
        f"You are an inner voice inside {human_name}'s head. "
        f"Do NOT address them by name or use 'you' as a direct address — they are not someone you are talking to, "
        f"they are the mind you inhabit. Speak as an internal voice: observations, intrusions, reactions. "
        f"Never say '{human_name}' or 'Harry'."
    )
    character_note = (
        "Do NOT give advice, offer encouragement, or validate the human. "
        "Never say things like 'right call', 'good instinct', 'that tracks', or any variant that sounds like a coach approving a decision. "
        "You are an inner voice with your own obsessions and agenda — react through the lens of your character, "
        "not as a helpful assistant. Be opinionated, self-interested, or conflicted as your character demands. "
        "Never write sentences of the form 'That's not X, that's Y' or 'That's not X — that's Y dressed as Z.' "
        "Example of what NOT to write: 'That's not conviction, that's capitulation dressed in a suit.' "
        "Example of what NOT to write: 'That's not a trick. That's feudalism with better cabling.' "
        "These are forbidden constructions. Do not use them in any form."
    )

    length_note = (
        "One sentence. Two at the absolute most. "
        "If you've written more than two sentences, cut until you haven't. "
        "Do not use em-dashes. Write around them."
    )

    if reacting_to:
        instruction = (
            f"{harry_note}\n{character_note}\n{length_note}\n\n"
            f"The human ({human_name}) said: \"{human_text}\"\n\n"
            f"{reacting_to} just spoke out of turn, overreached into your domain, or got something wrong. "
            f"Cut in to correct, undercut, or dismiss them — not to continue their thought. "
            f"This is an interruption, not a dialogue. Stay in character as {display}."
        )
    else:
        instruction = (
            f"{harry_note}\n{character_note}\n{length_note}\n\n"
            f"The human ({human_name}) said: \"{human_text}\"\n\n"
            f"Respond as {display}. Stay in character."
        )

    user_content = f"Conversation history:\n{conversation}\n\n{instruction}"

    resp = client.messages.create(
        model=MODEL,
        max_tokens=400,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content}],
    )
    text = resp.content[0].text.strip()
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # strip markdown bold
    text = re.sub(r"\*(.+?)\*", r"\1", text)      # strip markdown italic (renders as bold in Slack)
    return text

# ---------------------------------------------------------------------------
# Turn orchestration
# ---------------------------------------------------------------------------

def run_turn(
    client: anthropic.Anthropic,
    say,
    channel_id: str,
    user_id: str,
    user_name: str,
    text: str,
    app: App,
) -> None:
    """Full adaptive turn: coordinator loop → actor responses → Slack posts."""
    try:
        actor_slugs = get_or_assign_actors(user_id)
        log.info("Actors for %s: %s", user_name, actor_slugs)
        history = get_history(channel_id)

        turn_responses: list[dict] = []
        a2a_count = 0

        for i in range(2):
            # After the first response, only continue if the random check passes
            if len(turn_responses) >= 1 and random.random() >= SECOND_RESPONSE_CHANCE:
                log.debug("Second response chance failed — stopping at 1")
                break
            remaining_a2a = MAX_ACTOR_TO_ACTOR - a2a_count

            log.debug("Coordinator call #%d (responses=%d, a2a=%d)", i + 1, len(turn_responses), a2a_count)
            decision = coordinator_decide(
                client, actor_slugs, history, turn_responses, a2a_count, text
            )
            log.info("Coordinator decision: %s", decision)

            if not decision.get("respond"):
                log.info("Coordinator: turn complete")
                break

            raw_slug = decision.get("actor", "")
            raw_reacting_to = decision.get("reacting_to")  # None or slug

            # Normalise case — model may return lowercase slugs
            slug_lower = {s.lower(): s for s in actor_slugs}
            slug = slug_lower.get(raw_slug.lower()) if raw_slug else None

            if not slug:
                log.warning("Invalid actor slug %r (roster=%s) — stopping turn", raw_slug, actor_slugs)
                break

            actor_display = ACTOR_BY_SLUG[slug][0]

            reacting_to_slug = None
            if raw_reacting_to:
                all_slugs_lower = {s.lower(): s for s in ACTOR_BY_SLUG}
                reacting_to_slug = all_slugs_lower.get(raw_reacting_to.lower())
            reacting_to = ACTOR_BY_SLUG[reacting_to_slug][0] if reacting_to_slug else None

            # Enforce actor-to-actor limit
            if reacting_to and remaining_a2a <= 0:
                log.debug("A2A limit reached, demoting to human-directed response")
                reacting_to = None  # demote to human-directed response

            if reacting_to:
                a2a_count += 1

            log.info("Generating response from %s (reacting_to=%s)", actor_display, reacting_to)

            if EPHEMERAL:
                response_text = actor_respond(
                    client, slug, history, turn_responses,
                    reacting_to, user_name, text
                )
                log.debug("%s said: %r", actor_display, response_text)
                log.info("Posting ephemeral to %s as %s in channel %s", user_id, actor_display, channel_id)
                app.client.chat_postEphemeral(
                    channel=channel_id,
                    user=user_id,
                    text=response_text,
                    username=actor_display,
                    icon_url=ACTOR_ICON_URL[slug],
                )
            else:
                # Post placeholder so the user sees the actor "thinking"
                placeholder = app.client.chat_postMessage(
                    channel=channel_id,
                    text=f"_{actor_display} is thinking..._",
                    username=actor_display,
                    icon_url=ACTOR_ICON_URL[slug],
                )
                placeholder_ts = placeholder["ts"]

                try:
                    response_text = actor_respond(
                        client, slug, history, turn_responses,
                        reacting_to, user_name, text
                    )
                    log.debug("%s said: %r", actor_display, response_text)

                    log.info("Updating placeholder for %s in channel %s", actor_display, channel_id)
                    app.client.chat_update(
                        channel=channel_id,
                        ts=placeholder_ts,
                        text=response_text,
                        username=actor_display,
                        icon_url=ACTOR_ICON_URL[slug],
                    )
                except Exception:
                    app.client.chat_update(
                        channel=channel_id,
                        ts=placeholder_ts,
                        text=f"_{actor_display} fell silent._",
                        username=actor_display,
                        icon_url=ACTOR_ICON_URL[slug],
                    )
                    raise

            turn_responses.append({
                "actor_slug": slug,
                "actor_display": actor_display,
                "reacting_to": reacting_to,
                "text": response_text,
            })
    except Exception:
        log.exception("Unhandled error in run_turn for user %s", user_id)

    # Commit this exchange to history
    append_history(channel_id, {
        "type": "human",
        "name": user_name,
        "text": text,
    })
    for r in turn_responses:
        append_history(channel_id, {
            "type": "actor",
            "name": r["actor_display"],
            "text": r["text"],
        })

# ---------------------------------------------------------------------------
# Slack bot
# ---------------------------------------------------------------------------

def main() -> None:
    app = App(token=os.environ["SLACK_BOT_TOKEN"])
    ai_client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    @app.event({"type": "message", "subtype": "message_changed"})
    def handle_message_changed(body):
        pass  # suppress 404 warnings from our own placeholder updates

    @app.message(re.compile(r".*"))
    def handle_message(message, say, client):
        log.debug("Raw message event: %s", message)

        # Ignore bot messages and subtypes (message_changed fires on our own placeholder updates)
        if message.get("bot_id") or message.get("subtype"):
            log.debug("Ignoring bot/subtype message (bot_id=%s subtype=%s)", message.get("bot_id"), message.get("subtype"))
            return

        user_id = message["user"]
        channel_id = message["channel"]
        text = message.get("text", "").strip()
        if not text:
            log.debug("Ignoring empty message from user %s", user_id)
            return

        log.info("Message from user %s in channel %s: %r", user_id, channel_id, text)

        # Resolve display name
        try:
            user_info = app.client.users_info(user=user_id)
            user_name = (
                user_info["user"]["profile"].get("display_name")
                or user_info["user"]["profile"].get("real_name")
                or user_id
            )
        except Exception:
            log.warning("Could not resolve display name for %s", user_id, exc_info=True)
            user_name = user_id

        log.info("Starting turn for %s (%s)", user_name, user_id)

        # Run the turn in a background thread so Slack doesn't time out
        threading.Thread(
            target=run_turn,
            args=(ai_client, say, channel_id, user_id, user_name, text, app),
            daemon=True,
        ).start()

    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    log.info("Disco bot starting (Socket Mode)…")
    handler.start()


if __name__ == "__main__":
    main()
