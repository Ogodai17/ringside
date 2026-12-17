"""
Why a username + password player can never be signed in to someone else's
account (supabase/setup.sql, set_username, says the same).

The sign-in form turns the name typed into the hidden login address
(name@users.pickafight.now) and hands that address and the password to
Supabase, which checks the password of the account with that address.
The database is not asked anything on the way: no saved username, no
profile, nothing a player can change, plays a part in which account is
signed in. pwSubmit() is cut out of templates/index.html and run in Node as
it is, with Supabase and the database replaced by recorders.
"""
import json

import guest_side

_DRIVER = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const calls = [];
const fields = {pwUser: {value: input.name}, pwPass: {value: 'secret-password'}, pwErr: {textContent: ''},
                pwSignin: {disabled: false}, pwSignup: {disabled: false}};
const document = {getElementById: id => fields[id]};
const window = {};
const DB = {};
let captchaToken = null, pwPendingName = null;
function resetCaptcha(){}
async function rpc(name, args){ calls.push(['rpc', name, args]); return true; }
const sb = {auth: {
  signInWithPassword: async a => { calls.push(['signIn', a.email, a.password]); return {error: null}; },
  signUp: async a => { calls.push(['signUp', a.email, a.password]); return {data: {session: {}}, error: null}; },
}};
%s
pwSubmit(input.mode).then(() => process.stdout.write(JSON.stringify(calls)));
"""


def submit(mode: str, name: str) -> list:
    source = guest_side.TEMPLATE.read_text(encoding="utf-8")
    assert "\nasync function pwSubmit(" in source
    source = source.replace("\nasync function pwSubmit(", "\nfunction pwSubmit(")
    pw_domain = source[source.index("const PW_DOMAIN="):].split("\n", 1)[0]
    pw_login = source[source.index("const pwLogin ="):].split("\n", 1)[0]
    script = _DRIVER % "\n".join([pw_domain, pw_login, "async " + guest_side.js_function("pwSubmit", source)])
    return guest_side.run_node(script, {"mode": mode, "name": name})


def test_signing_in_asks_the_database_nothing_and_uses_only_the_name_typed():
    for name in ("bob", "Bob", "BOB_99"):
        assert submit("signin", name) == [["signIn", name.lower() + "@users.pickafight.now", "secret-password"]]


def test_signing_up_checks_the_name_then_makes_the_login_from_it():
    assert submit("signup", "Carol") == [["rpc", "username_available", {"p_name": "Carol"}],
                                         ["signUp", "carol@users.pickafight.now", "secret-password"]]
