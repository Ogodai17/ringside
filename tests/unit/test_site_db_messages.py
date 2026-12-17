"""
The site shows the database's own words when the database turns a
scorecard down (supabase/setup.sql, submit_score), and its usual "offline"
note for anything else. submitPick() is cut out of templates/index.html and
run in Node as it is, with the database call replaced by one that fails.
"""
import json
import re
from pathlib import Path

import guest_side

ROOT = Path(__file__).resolve().parents[2]
SETUP_SQL = (ROOT / "supabase" / "setup.sql").read_text(encoding="utf-8")

_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const DB = {}, user = {id: 'someone'}, toasts = [];
let scNudged = false;
function showToast(t){ toasts.push(t); }
async function rpc(){ throw new Error(input.message); }
%s
submitPick('f1', 1, 'a109').then(() => process.stdout.write(JSON.stringify(toasts)));
"""


def toast_for(message: str) -> list[str]:
    source = guest_side.TEMPLATE.read_text(encoding="utf-8")
    assert "\nasync function submitPick(" in source
    source = source.replace("\nasync function submitPick(", "\nfunction submitPick(")
    script = _DRIVER % ("async " + guest_side.js_function("submitPick", source))
    done = guest_side.subprocess.run([guest_side.node(), "-e", script], input=json.dumps({"message": message}),
                                     capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def submit_score_refusals() -> list[str]:
    body = SETUP_SQL[SETUP_SQL.index("function public.submit_score("):]
    body = body[:body.index("end $$;")]
    found = re.findall(r"raise exception '([A-Z][^']+)'", body) + re.findall(r"then '([A-Z][^']+)'", body)
    found += [m + "4" for m in re.findall(r"else '([A-Z][^']+ )' \|\| p_round", body)]
    return found


def test_the_database_has_the_refusals_this_test_expects():
    assert sorted(submit_score_refusals()) == sorted([
        "This bout was cancelled, so there is nothing to score",
        "Scorecards open when the event starts",
        "This fight is scored as a whole, not round by round",
        "This fight has no round 4",
    ])


def test_a_refused_scorecard_says_why_in_plain_words():
    for message in submit_score_refusals():
        assert toast_for(message) == ["Saved on this device — " + message[0].lower() + message[1:]], message


def test_anything_else_is_still_the_offline_note():
    for message in ("TypeError: Failed to fetch", "unknown fight", "invalid round score", ""):
        assert toast_for(message) == ["Saved on this device — fan scores are offline right now"], message
