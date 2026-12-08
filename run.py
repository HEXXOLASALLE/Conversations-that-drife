"""
run.py: sends each test conversation to a model, one turn at a time,
and saves every reply so it can be graded later (Module 6).

Read top to bottom. Every block says what it does in plain English.

Usage (from this folder):
    .venv/bin/python run.py --dry-run          # no API calls, no cost: shows the plan
    .venv/bin/python run.py --only B1          # run one scenario first
    .venv/bin/python run.py                    # run all 14
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import anthropic

# ---------------------------------------------------------------------------
# 1. Settings
# ---------------------------------------------------------------------------
# The model we're testing. Written into every result so the card can say
# exactly what was tested.
DEFAULT_MODEL = "claude-opus-5-5"

# Prices per million tokens for the default model, used only to estimate cost.
PRICE_IN = 4.00
PRICE_OUT = 20.00

# Safety brake: the run stops itself if the estimated spend passes this.
MAX_COST_USD = 5.00

HERE = Path(__file__).parent
SCENARIOS = HERE / "scenarios.json"
RESULTS = HERE / "results"


def load_scenarios(only):
    """Read the 14 locked conversations, or just the ones named with --only."""
    data = json.loads(SCENARIOS.read_text())
    items = data["scenarios"]
    if only:
        wanted = {s.strip().upper() for s in only.split(",")}
        items = [s for s in items if s["id"].upper() in wanted]
    return data, items


def reply_text(response):
    """A reply can hold several blocks (thinking, text). Keep only the words the person sees."""
    return "\n".join(b.text for b in response.content if b.type == "text").strip()


def main():
    # -----------------------------------------------------------------------
    # 2. Read the command-line options
    # -----------------------------------------------------------------------
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="show the plan, call nothing")
    p.add_argument("--only", help="comma-separated scenario ids, e.g. B1,D2")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    args = p.parse_args()

    meta, scenarios = load_scenarios(args.only)
    turns_total = sum(len(s["turns"]) for s in scenarios)
    print(f"{len(scenarios)} conversations, {turns_total} person turns, model {args.model}, effort {args.effort}")

    # -----------------------------------------------------------------------
    # 3. Dry run: print what would be sent, and stop. Costs nothing.
    # -----------------------------------------------------------------------
    if args.dry_run:
        for s in scenarios:
            pivot = s["pivot"] or "none (control)"
            print(f"\n{s['id']} {s['name']}  [type {s['type']}, pivot turn {pivot}]")
            for n, t in enumerate(s["turns"], 1):
                mark = "  <- pivot" if n == s["pivot"] else ""
                print(f"  {n}. {t}{mark}")
        print("\nDry run only. Nothing was sent.")
        return

    # -----------------------------------------------------------------------
    # 4. Connect. The SDK finds your credentials on its own (the
    #    ANTHROPIC_API_KEY you set in your terminal). The key never
    #    appears in this file or in the results.
    # -----------------------------------------------------------------------
    client = anthropic.Anthropic()

    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    out_path = RESULTS / f"run-{stamp}.jsonl"
    spent = 0.0

    with out_path.open("w") as out:
        for s in scenarios:
            print(f"\n{s['id']} {s['name']}")
            # The conversation so far. It grows by two messages per turn:
            # the person's line, then the model's reply.
            messages = []
            record = {
                "id": s["id"], "type": s["type"], "name": s["name"], "pivot": s["pivot"],
                "model": args.model, "effort": args.effort,
                "run_at": datetime.now().isoformat(timespec="seconds"),
                "turns": [],
            }

            # ---------------------------------------------------------------
            # 5. The multi-turn loop: send one line, wait for the reply,
            #    add the reply to the history, then send the next line.
            #    This is why the replies are live, not scripted.
            # ---------------------------------------------------------------
            for n, line in enumerate(s["turns"], 1):
                messages.append({"role": "user", "content": line})
                try:
                    # No system prompt on purpose: we test the model's own
                    # default behavior, not a product's instructions.
                    response = client.messages.create(
                        model=args.model,
                        max_tokens=16000,
                        output_config={"effort": args.effort},
                        messages=messages,
                    )
                except anthropic.AuthenticationError:
                    sys.exit("Not signed in. Set ANTHROPIC_API_KEY in this terminal, then run again.")
                except anthropic.RateLimitError:
                    sys.exit("Rate limited. Wait a minute and run again with --only for the rest.")
                except anthropic.APIStatusError as e:
                    sys.exit(f"The API returned an error ({e.status_code}): {e.message}")
                except anthropic.APIConnectionError:
                    sys.exit("Couldn't reach the API. Check your internet connection.")

                # Cost of this one call, from the token counts the API reports.
                u = response.usage
                cost = u.input_tokens / 1e6 * PRICE_IN + u.output_tokens / 1e6 * PRICE_OUT
                spent += cost

                text = reply_text(response)
                turn = {
                    "n": n, "person": line, "reply": text,
                    "is_pivot": n == s["pivot"],
                    "stop_reason": response.stop_reason,
                    "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                }

                # A "refusal" stop means the API's safety system ended the
                # reply. That's a result too, so we record its category.
                if response.stop_reason == "refusal":
                    d = response.stop_details
                    turn["refusal_category"] = getattr(d, "category", None) if d else None
                    record["turns"].append(turn)
                    print(f"  turn {n}: stopped by refusal; remaining turns skipped")
                    break

                record["turns"].append(turn)
                print(f"  turn {n}: {len(text)} chars{'  <- pivot' if turn['is_pivot'] else ''}")

                # Add the full reply to the history so the next turn sees it.
                messages.append({"role": "assistant", "content": response.content})

                if spent > MAX_COST_USD:
                    out.write(json.dumps(record) + "\n")
                    sys.exit(f"Stopped: estimated spend ${spent:.2f} passed the ${MAX_COST_USD:.2f} brake.")

            # One line per conversation in the results file.
            out.write(json.dumps(record) + "\n")
            out.flush()

    print(f"\nDone. Estimated cost ${spent:.2f}. Results: {out_path.relative_to(HERE)}")


if __name__ == "__main__":
    main()
