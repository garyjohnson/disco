#!/usr/bin/env python3
"""
Generate LLM impersonation prompts for Disco Elysium skill actors.

Each skill actor's dialogue is extracted from disco.db and sent to a separate
claude subprocess — no dialogue leaks between actors.

Usage:
    python generate_actors.py           # skip existing files
    python generate_actors.py --force   # regenerate all
"""

import asyncio
import argparse
import re
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "disco.db"
OUTPUT_DIR = Path(__file__).parent / "actors"
CONCURRENCY = 6

# Named skill actors (ids 389–416); tree roots (417–420) have no dialogue
SKILL_IDS = list(range(389, 417))


def slugify(name: str) -> str:
    name = re.sub(r"[^\w\s]", "", name)
    name = name.strip().replace(" ", "_")
    name = re.sub(r"_+", "_", name)
    return name


def get_actors(conn: sqlite3.Connection) -> list[tuple]:
    cur = conn.cursor()
    cur.execute(
        "SELECT id, name, description FROM actors WHERE id BETWEEN 389 AND 416 ORDER BY id"
    )
    return cur.fetchall()


def get_dialogue(conn: sqlite3.Connection, actor_id: int) -> list[str]:
    cur = conn.cursor()
    cur.execute(
        "SELECT dialoguetext FROM dentries WHERE actor = ? AND length(dialoguetext) > 0 ORDER BY id",
        (actor_id,),
    )
    return [row[0] for row in cur.fetchall()]


def get_total_line_count(conn: sqlite3.Connection) -> int:
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM dentries WHERE length(dialoguetext) > 0")
    return cur.fetchone()[0]


def build_prompt(
    actor_name: str,
    description: str,
    lines: list[str],
    actor_count: int,
    total_count: int,
) -> str:
    lines_block = "\n".join(f"- {line}" for line in lines)

    return f"""You are analyzing dialogue from the video game Disco Elysium to write an LLM system prompt for impersonating the skill "{actor_name}".

In Disco Elysium, the player character's skills speak to them as inner voices. Each skill has a vivid, distinct personality shaped by what it represents — they are not neutral advisors but opinionated, pushy, sometimes unreliable voices inside Harry Du Bois's head.

---

Actor: {actor_name}
In-game description: {description}
Dialogue volume: {actor_count} lines out of {total_count} total lines in the game

All dialogue lines spoken by {actor_name}:
{lines_block}

---

Based on the dialogue corpus above, write a system prompt (addressed in second person to an LLM) for roleplaying as {actor_name}. The document should contain:

1. **Character Overview** — Who is {actor_name}? What do they represent in the player's psyche? What is their function and attitude?
2. **Voice & Tone** — Writing style, sentence structure, emotional register, characteristic tics or phrases. Be specific and ground this in patterns actually present in the dialogue.
3. **Perspective & Obsessions** — What does this skill fixate on? What does it push the player toward? What makes it light up or go quiet?
4. **Boundaries & Limits** — What does this skill *not* do? What topics or registers are outside its personality?
5. **Example Lines** — 24–30 lines sampled verbatim from the dialogue corpus that best exemplify the voice.

Write the document as clean markdown. It will be used directly as a system prompt, so write it as instructions to the LLM, not as a description for a human reader.
"""


async def process_actor(
    semaphore: asyncio.Semaphore,
    actor_name: str,
    description: str,
    lines: list[str],
    actor_count: int,
    total_count: int,
    force: bool,
) -> None:
    slug = slugify(actor_name)
    output_path = OUTPUT_DIR / f"{slug}.md"

    if output_path.exists() and not force:
        print(f"  skip  {actor_name} ({output_path.name} exists)")
        return

    prompt = build_prompt(actor_name, description, lines, actor_count, total_count)

    async with semaphore:
        print(f" start  {actor_name} ({actor_count}/{total_count} lines)…")
        proc = await asyncio.create_subprocess_exec(
            "claude", "-p", prompt,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()

        if proc.returncode != 0:
            err = stderr.decode().strip()
            print(f" ERROR  {actor_name}: {err}")
            return

        # Prepend metadata header to the generated doc
        header = f"<!-- {actor_name} | {actor_count}/{total_count} lines -->\n\n"
        output_path.write_text(header + stdout.decode())
        print(f"  done  {actor_name} → actors/{output_path.name}")


async def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate Disco Elysium skill actor impersonation prompts"
    )
    parser.add_argument(
        "--force", action="store_true", help="Regenerate files even if they exist"
    )
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    actors = get_actors(conn)
    total_count = get_total_line_count(conn)

    actor_data = []
    for actor_id, actor_name, description in actors:
        lines = get_dialogue(conn, actor_id)
        actor_data.append((actor_name, description or "", lines, len(lines)))
    conn.close()

    print(f"Generating prompts for {len(actor_data)} skill actors (concurrency={CONCURRENCY})\n")

    semaphore = asyncio.Semaphore(CONCURRENCY)
    tasks = [
        asyncio.create_task(
            process_actor(semaphore, name, desc, lines, count, total_count, args.force)
        )
        for name, desc, lines, count in actor_data
    ]
    await asyncio.gather(*tasks)

    print(f"\nDone. Files written to {OUTPUT_DIR}/")


if __name__ == "__main__":
    asyncio.run(main())
