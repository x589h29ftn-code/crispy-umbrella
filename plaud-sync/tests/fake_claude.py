"""Doet Claude Code na: dezelfde opties en dezelfde uitvoer, zonder account of internet."""

import json
import os
import sys
import time

args = sys.argv[1:]
sys.stdin.reconfigure(encoding="utf-8")
mode = os.environ.get("FAKE_CLAUDE", "")


def send(message):
    print(json.dumps(message), flush=True)


if args[:2] == ["auth", "status"]:
    send({"loggedIn": mode != "logout", "subscriptionType": "team"})
    sys.exit()

prompt = sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.listdir(".")}) + "\n")
if mode == "oud":
    sys.exit("error: unknown option '--safe-mode'")
if mode == "limiet":
    send({"type": "result", "subtype": "success", "is_error": True, "result": "You've hit your session limit"})
    sys.exit(1)
if "alle concrete acties" in prompt:
    answer = "- Facturen sturen | klant | 2026-09-25\n- Aftrek nakijken | - | -\n- Bellen | Otto | volgende week"
elif "mindmap" in prompt:
    answer = "Kwartaalgesprek\n- Btw\n  - Aangifte **derde** kwartaal\n  - Facturen september\n- Investering\n  - Nieuwe oven"
elif "kopregel" in prompt:
    answer = "# Kwartaalgesprek bakkerij\n\n## Afspraken\n- Facturen sturen [00:00:12]\n- <img src=x onerror=alert(1)>\n"
else:
    answer = "De facturen komen **vrijdag** [00:00:12]."
send({"type": "system", "subtype": "init"})
send({"type": "system", "subtype": "anders", "event": "tekst"})
for i in range(0, len(answer), 9):
    delta = {"type": "text_delta", "text": answer[i : i + 9]}
    send({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}})
    time.sleep(0.3 if mode == "traag" else 0.01)
send({"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn", "result": answer})
