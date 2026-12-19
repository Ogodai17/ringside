# Turning on accounts, leaderboard and fan scorecards

The site works without this (guest mode). These steps switch on Google/Discord
sign-in, server-side picks, the leaderboard and the community scorecard.
About 30 minutes, one time. Do them in order.

## 1. Create the database (Supabase, free)
1. Sign up at **supabase.com** → **New project**. Name it `pickafight`, pick a
   strong database password (save it in your password manager), region **West US**.
2. When it's ready: left menu **SQL Editor** → **New query** → paste the whole of
   [`supabase/setup.sql`](supabase/setup.sql) → **Run**. It should say "Success".

## 2. Allow your site to receive sign-ins
**Authentication → URL Configuration**
- **Site URL:** `https://pickafight.now`
- **Redirect URLs:** add `https://pickafight.now/` and `https://pickafight.now/index.html`

## 3. Google sign-in
1. In Supabase: **Authentication → Sign In / Providers → Google** — copy the
   **Callback URL** (looks like `https://xxxx.supabase.co/auth/v1/callback`).
2. Go to **console.cloud.google.com** → create a project (`Pick A Fight`).
3. Open **Google Auth Platform**:
   - **Branding:** app name `Pick A Fight`, your support email.
   - **Audience:** External.
   - **Data Access:** add the `openid` scope (email and profile are already there).
   - **Clients → Create client → Web application**
     - Authorized JavaScript origins: `https://pickafight.now`
     - Authorized redirect URIs: the Supabase **Callback URL** from step 1
4. Copy the **Client ID** and **Client Secret** → back in Supabase's Google
   provider page, paste both, switch it **on**, **Save**.
5. Back in **Google Auth Platform → Audience**, click **Publish app** so the
   status is **Published** (in "Testing", Google shows players a testing
   warning). We only ask for basic sign-in info, so no Google review is needed.
   Your app name/logo only appear on Google's screen after the optional brand
   verification, which can take a few business days.

## 4. Discord sign-in
1. **discord.com/developers** → **New Application** → name `Pick A Fight`.
2. Left menu **OAuth2** → **Redirects → Add Redirect** → paste the same Supabase
   **Callback URL** → **Save Changes**.
3. Copy **Client ID** and **Client Secret** → Supabase **Authentication →
   Providers → Discord** → paste, switch **on**, **Save**.

## 5. Let GitHub sync fights and settle picks
1. Supabase: **Project Settings → API Keys** → copy the **secret** key
   (`sb_secret_…`). This one is private — it only goes into GitHub.
2. GitHub repo → **Settings → Secrets and variables → Actions → New repository
   secret** → Name `SUPABASE_SECRET_KEY`, value = the secret key → **Add secret**.

## 6. Send Claude two things (both are public by design)
- **Project URL** (`https://xxxx.supabase.co`, under Project Settings → Data API)
- **Publishable key** (`sb_publishable_…`, under Project Settings → API Keys)

Never send or paste the **secret** key anywhere except the GitHub secret in
step 5. The site build refuses to run if a secret key ends up in
`site_config.json`.

---
After step 6, Claude adds the URL + publishable key to `site_config.json`, the
site rebuilds with a **Sign in** button, and the next daily run syncs fights
into the database.

`sign_in_providers` in `site_config.json` lists which sign-in buttons show
(`"google,discord"` by default). Set it to `"google"` until the Discord app in
step 4 exists, so players never see a button that doesn't work.

---

# Discord feed (optional, works without the database)

Posts the week's cards and the results to a Discord channel, with links back
to the site. Nothing else — no picks from Discord.

1. In the Discord server: **Server Settings → Integrations → Webhooks → New
   Webhook** → pick the channel → **Copy Webhook URL**. (Any server admin can
   do this for their own server and send you the URL.)
2. GitHub repo → **Settings → Secrets and variables → Actions → New repository
   secret** → Name `DISCORD_WEBHOOKS`, value = the URL. Several servers: one
   URL per line.
3. Done. The daily run posts upcoming cards within 7 days and results the
   morning after — always after the new data is on the site and picks are
   settled. Once the database (above) is live, decisions also get the
   People's Scorecard verdict ("Fans say robbery · 72%").

To preview a post without sending: `python scraper/discord_feed.py --dry-run`.

**Adding or removing a server**

- *Add:* put its webhook URL on a new line of the `DISCORD_WEBHOOKS` secret.
  On the next run that server gets one message with this week's cards. It
  does not get results from before it was added. After that it gets
  everything, like the others.
- *Remove:* delete its line from the secret. Nothing else to do.
- *Replace* (a server made a new webhook): swap the line. To the feed that is
  one removed and one added.

**What the feed remembers** — `data/discord_feed_state.json`

The feed writes down what it has posted, so nothing goes out twice. You
never need to edit this file, but you can read it:

- `sent` has one entry per announcement, with the event's title and which
  webhooks have it. If one server's webhook fails, only that server gets the
  post on the next run; the servers that already have it get nothing twice.
- An event is filed under where it comes from (its onefc.com page or its ESPN
  number), so it is not announced again when it is renamed. When onefc.com or
  ESPN moves a card to a new address, it stays filed under the first one. If the feed
  can't read that from the event's link (no link, or a link written in a
  new way), it files the event under its title and day instead. The worst
  that can do is announce a renamed event once more; it never hides one.
- A webhook is listed only as 12 letters and digits, its *fingerprint*. A
  webhook URL works like a password (whoever has it can post to that
  channel) and this file is public, so the URL itself is never written
  there or in the run's log. The fingerprint is safe to show: it is worked
  out from the URL, but there is no way to work the URL back out of it.
- `posted` is the list from before the feed kept track per webhook. It is
  only read, and empties itself as its entries pass 90 days.
- To post something again: delete its entry from `sent` (and its line from
  `posted`, if it has one). Keep the file valid — if it can't be read the
  feed posts nothing and the run turns red, rather than posting the whole
  week again. Edit it only while no run is in progress (GitHub → **Actions**
  shows a yellow dot next to a run that is still going): the run writes
  this file too, and if both of you change it at once the run's version is
  not saved and its Discord posts go out a second time on the next run.

**When a run turns red because of Discord**

- *"Discord post reached nobody"*: no webhook took the post (Discord was
  down, or the only webhook is broken). Nothing is marked as posted; the
  next run tries again.
- *"Discord webhook keeps failing"*: one webhook has failed three runs in a
  row — most likely that server deleted it. The message says which entry of
  the secret it is (1 = first line). Remove that line or paste a new URL.
- *"Discord feed memory unreadable"*: see the last point above.

A single webhook missing a single post does not turn the run red. It shows
as a yellow warning and is retried by itself.

One more yellow warning, which should never appear: *"Two events look like
one to the Discord feed"*. Two different events on the calendar came with
the same onefc.com page or the same ESPN number. Both are posted, so
nothing is lost that day, but the feed can no longer tell those events
apart — ask for help when you see it.

---

# Username + password accounts (optional)

For players who don't want to link Google or Discord. No email is collected:
each account signs in with a hidden address `<username>@users.pickafight.now`
(never emailed), so **there is no password reset** — and a password account
keeps its username for good.

1. Run the latest `supabase/setup.sql` in the SQL Editor (adds
   `username_available()` and the username lock). If the database already
   has picks, read "Updating the database" below first.
2. **Authentication → Sign In / Providers:** turn **Confirm email** off;
   in the **Email** provider set **Minimum password length** to 8.
3. **Cloudflare → Turnstile → Add widget**, hostname `pickafight.now`,
   mode Managed. Put the **Site key** in `site_config.json` as
   `turnstile_site_key` (public). Paste the **Secret key** into Supabase
   **Authentication → Attack Protection → Captcha** (provider: Turnstile).
4. Add `password` to `sign_in_providers` (e.g. `"google,discord,password"`).

---

# Updating the database (when `supabase/setup.sql` has changed)

`supabase/setup.sql` is safe to paste again at any time — with one exception,
the first time you paste the version that has the **settlement safety net**
(the one whose first lines carry an "UPGRADING" box).

From that version on, `settle_all()` refunds every pick that is still pending
10 days after its fight, so no stake can stay locked forever. A refund can't
be taken back. Some of the picks waiting today are on bouts the scraper only
renamed, or listed the other way round, and those are meant to be settled on
the real result instead. So, once, **in this order**, each in Supabase →
**SQL Editor → New query → Run**:

1. [`supabase/oneoff/2026-12-01-count-stranded-picks.sql`](supabase/oneoff/2026-12-01-count-stranded-picks.sql)
   — only looks: which fights have picks waiting, and how much.
2. [`supabase/oneoff/2026-12-02-remap-renamed-bouts.sql`](supabase/oneoff/2026-12-02-remap-renamed-bouts.sql)
   — moves the picks from the renamed bouts onto the fight that got the result.
3. [`supabase/setup.sql`](supabase/setup.sql), then a new query with the one
   line `select settle_all();`

Don't paste `setup.sql` first. The sync job calls `settle_all()` at least once
a day and whenever the site's code or settings change on `main`, so there may
be only minutes before the old picks are refunded. If it happened anyway, run step 2 straight away.

Until step 3 is done, every sync shows a yellow "Database setup is out of
date" note in GitHub Actions. That is only a reminder: fights, results and
normal payouts keep working on the old setup.

**What the safety net does from then on**

- A bout that is dropped from a card, or never gets a result: its picks are
  refunded — once the card has started and the bout has been missing from it
  for 3 days, and in any case 10 days after the start. (Usually it doesn't
  come to that any more: the scrapers now mark a pulled bout as cancelled
  themselves, within a day or two — see "When a bout is pulled from a card"
  below. The safety net is for what they can't be sure about.)
- A bout that is in the database twice with the two fighters swapped (from
  before fights kept their key, see below): the picks on the older listing
  are settled on the real result, automatically.
- A bout that has left its card takes no new picks ("This bout is no longer
  on the card").

**When a result is corrected (paste `setup.sql` once more)**

Sources put results right now and then: a winner swapped (ONE Friday Fights
180, Caliskan v Onodera, was first written the wrong way round), a method or
round corrected, a win overturned to a No Contest, or a method that was
unknown filled in later. Picks used to be settled once, on the first result,
and never again. From this version on they are settled again.

*First:* if you have not yet done the safety-net steps above (the two
one-off files, **then** `setup.sql`, then `select settle_all();`), do those,
in that order. Their `setup.sql` step is this paste, so don't paste it
again; just look at what it shows at the end (see the next paragraph). Pasting
`setup.sql` before the one-off files refunds picks the repair was meant to
move, and a refund can't be undone. If GitHub Actions shows a yellow note
naming the one-off files, that note is the one to follow.

*What you do, once (safety-net steps already done):* paste the current [`supabase/setup.sql`](supabase/setup.sql)
into Supabase → **SQL Editor → New query → Run**, and look at what the editor
shows at the end. Usually "Success. No rows returned": then that's all (no
`select settle_all();` needed). If it shows a list of picks, read "Picks
settled before a correction" below. Do it as soon as this version is on
`main`, ideally before its first daily run: the first runs fill in the method
for ten UFC bouts of the last two weeks whose method was unknown (UFC Fight
Night of 5 December and UFC 335), and only a change the database sees
*after* the paste is settled again. If those methods reach the database
first, the method picks on those bouts that were refunded while the method
was unknown simply stay refunded: nobody loses or gains anything, they are
just not settled on the real method, and the list at the end of the paste
does not show them. Until you paste it, every sync shows a
yellow "Database setup is out of date" note; everything else keeps working
as before.

*What players see when a result is corrected:*

- Each pick on that fight comes to show what it is worth on the new result:
  a "won" pick that was wrong becomes "lost" and its winnings are taken back;
  a "lost" pick that was right becomes "won" and is paid; a refund on a draw
  or No Contest that turns out to have a winner is settled as won or lost
  (and the other way round).
- **Taking winnings back happens at once**, in the same run that brings the
  corrected result to the site. If it waited, a player could see the new
  result on the site and spend the winnings on another pick first, where
  they could no longer be taken back.
- **Paying out waits** until the new result has stood for **12 hours**, so
  it is normally the next day's run that pays. Until then the pick shows
  "lost" next to a result that says it was right. If the source gets it
  wrong and puts it right again the same day, the winnings taken back are
  paid back the same way, 12 hours later: exactly what was taken.
- Only within **14 days** of the fight. After that, a pick stays as it is.
- Winnings are taken back only as far as the player's balance goes — never
  below 0. What couldn't be taken back is written down (see below) and not
  chased. If the result later flips back, the player is paid only what was
  really taken, so no one is paid twice.
- Never touched: a pick refunded by the safety net because no result came
  (refunds are final), and anything on a bout the scrapers cancelled.
  Nothing happens either when a result loses something it knew (a method
  that goes back to "unknown"): that is a hiccup in the source, not a
  correction.
- The leaderboard's won/settled counts, the profile stats and streaks
  follow the corrected picks. League tables count a pick in the week it was
  *first* settled, so a correction can change last week's numbers, not this
  week's. A player whose balance drops below 300 can claim the daily top-up,
  as always.
- Hot Takes are graded again the same way (aged well ↔ aged badly).
- Visitors who aren't signed in get the same in their own browser, the next
  time they open the site within the 14 days (without the 12-hour wait —
  their balance lives only in their browser).
- Discord does not post the change. The GitHub Actions run shows a blue
  note "ONE result corrected" / "UFC result corrected" naming the bout and
  both results, so you can tell players if it matters.

*To see why a balance is what it is:* every settlement, refund and
correction is a row in the `settlement_log` table (Supabase → **Table
Editor**, or SQL: `select * from settlement_log where fight_key = 'f2jpxib'
order by at;` — FF180, once you have run the one-off below; for any other
fight, put its key from `data/events.json` / `data/ufc_events.json`).
`balance_change` is what the balance really moved by; `shortfall` is
winnings a correction could not take back. Players can't see this table. The
log starts with this version: a pick settled before it shows only what
happened to it since.

**Picks settled before a correction (once, if the paste lists any)**

Before this version a pick was settled once and never again, so a result
corrected *before* you paste this version left its picks settled the wrong
way. The known case is ONE Friday Fights 180, Caliskan v Onodera (key
`f2jpxib`, 27 November): first written as a win for Onodera, put right as a
win for Caliskan on 30 November. The Onodera picks were paid, the Caliskan
picks lost. The database will **not** settle these again by itself: it only
acts on a change it sees itself, within 14 days of the fight, and this one
is older. Nothing moves money until you decide to.

So the paste of `setup.sql` ends by **listing** such picks: the fight, the
result now, the pick, what it was settled as (`settled_as`, `payout`) and
what it should be (`should_be`). Only certain cases are listed (a real
result that says everything the pick needs); a cancelled bout or a result
that has lost its method is left alone.

If the list is not empty and you want those picks put right, run
[`supabase/oneoff/2026-12-16-resettle-picks-settled-before-a-correction.sql`](supabase/oneoff/2026-12-16-resettle-picks-settled-before-a-correction.sql)
(SQL Editor → New query → Run). It settles exactly the listed picks on the
result as it is now, the way a correction does: a player who should have won
is paid; a player paid by mistake has the winnings taken back, only as far
as the balance goes (never below 0; the rest is written down as
`shortfall`). Every change is a row in `settlement_log`, and the file shows
one line per pick it changed. Hot Takes on those fights are graded again
too. **Paying out and taking back can't be undone**, so read the list
first. Running the file twice changes nothing more, and pasting `setup.sql`
again afterwards shows an empty list.

If you'd rather leave them, do nothing: the list just shows again each time
you paste `setup.sql`.

**Fights keep their key (nothing to do by hand)**

Every pick is stored against its fight's *key*, a short code like `fqc937o`.
The key used to be worked out again on every run from the event's name and
the two fighters' names, so a corrected spelling or two swapped corners gave
the fight a new key and left its picks behind. That is what step 2 above
repairs, once.

Now each fight gets its key the first time it is seen, and the key is saved
with the fight in `data/events.json` / `data/ufc_events.json` (`"key"`). It
is never changed afterwards. This needs no database change and no step by
hand: the first run after the update writes onto every fight already in the
data files the key the database already has for it.

- A fighter's name is **respelled**, the **event is renamed**, or the feed
  lists the **two fighters the other way round**: nothing happens to the
  picks. The site shows the new spelling, the fight keeps its key and which
  fighter is "A", and the picks are settled on the real result.
- An **opponent is replaced**: that is a different fight. It gets a new key,
  and the picks on the old pairing are refunded like those on any dropped
  bout (see above).
- Rare: onefc.com corrects a fighter's name *and* profile link, and it isn't
  certain which saved bout is meant — or it corrects both fighters of a bout
  in the same run. The scraper doesn't guess: the bout is
  treated as new, and its old picks are refunded, not lost. To settle them on
  the result instead, a remap like step 2 has to run before the card starts
  (`python tests/history_replay.py` lists bouts that lost their key; it needs
  the repository's full history, `git fetch --unshallow`).
- When a bout was matched only because a name is *nearly* the same (one
  fighter unchanged, the other one's name and profile link corrected), the
  run shows a yellow note "bout matched on a respelled name" in GitHub
  Actions. Have a look that it really is the same fighter.
- A yellow note "card found under a new address" means onefc.com (or ESPN)
  now has a card at a different address than the one it was saved from. The
  card was recognised by its day and its bouts instead, and every bout keeps
  its key. The card also keeps the address it was first saved under (as
  "first_source_id" in the data file), so the Discord feed knows it is the
  card it already announced and does not post it again. Nothing to do, as
  long as it really is the same card.
- A yellow note "fight key already in use" means a new bout would have got
  the key of another fight and was given a different one. **One or two of
  them** are as it should be (the same two fighters meeting again on a card
  with the same name, such as two "UFC Fight Night"s): nothing to do, it is
  only said so it can be found later.
  The same goes for a bout that was **cancelled and then listed again**:
  the run then also says "back after being cancelled" for it (see "When a
  bout is pulled from a card" below). Nothing to do.
  **Many of them for one card in the same run**, without "back after being
  cancelled", are something else: the card
  was most likely saved before at another address and could not be
  recognised (its day changed too, or most of its bouts did). Its bouts now
  have second keys and the picks made so far are on the first ones. They are
  refunded when the card starts (the safety net above), not lost — but to
  settle them on the results instead, a remap like step 2 has to run before
  the card starts. Pass the run's log on to whoever looks after the code.

**A card stays in the data file until two weeks after it is over**

A key lives in the data file, with its fight. A card that dropped out of
the file for a run used to come back as a new card, and any bout whose
names or corners had changed in the meantime came back under a new key.
(It happened once: UFC 335 was out of the file for one run in November,
when a newly announced card pushed it out of the first four.) Now:

- A card that hasn't started is read on every run for as long as onefc.com
  or ESPN lists it, also when newer cards are listed ahead of it. New cards
  are still only taken from the first four.
- When a card's page or feed can't be read in a run, the card stays exactly
  as it was saved, and the run shows a yellow note "card not updated". One
  such note now and then is harmless. The same card every day means the
  reader needs a look.
- A finished card stays in the file for 14 days after its date, whatever
  the source lists (a UFC card used to leave as soon as two newer ones had
  finished). It is read again on every run for those 14 days, also once
  every bout has its result, so a late result or a correction still
  arrives and is paid out (see "When a result is corrected"). That costs
  one or two extra page requests per run. After 14 days it leaves the
  file; by then the safety net has
  refunded anything still open. ESPN's two latest finished cards stay on
  the site however old they are, as before.
- A card that hasn't started and that the source no longer lists: see the
  next section.

**When a bout is pulled from a card (nothing to do by hand)**

onefc.com and ESPN don't announce that a bout is off. They just stop showing
it. Nothing in the database changed for this, and there is no step by hand.

*What players see*

1. The first run that doesn't find the bout: it stays on the card, greyed
   out, with "Off the card for now — no new picks". Picks already made wait.
   Nothing is refunded yet, because a page is sometimes simply wrong.
2. If the bout is back on a later run, the note goes away and nothing
   happened.
3. If it is still missing on a second run at least 20 hours after the first
   (in practice: the next day), it is shown as "Bout cancelled — picks
   refunded" and every pick on it gets its stake back at the next sync.
4. If a bout that was cancelled is listed again after all, the refunds
   stand. It appears on the card as a new bout that can be picked again.
5. A bout that moves to another event is cancelled on the old card in the
   same way and is a new bout on the new one. Picks don't move with it.
6. A cancelled bout that is booked again much later — weeks on, when its
   old card is long gone from the site — is a new bout as well and can be
   picked like any other. For this the data files keep a short list
   ("retired_keys") of the keys of cancelled bouts whose card has left the
   file, so that the new bout is never given the old, cancelled key. An
   entry leaves the list after a year. Nothing to do.

*When the refund comes — the whole timeline*

- **Before the card starts:** only the scrapers cancel a bout, by the rule
  above: missing on 2 runs in a row, at least 20 hours apart. Runs in which
  the page couldn't be read don't count. The database never refunds before
  a card starts.
- **When half or more of a card goes at once** (two of four bouts on an
  early card, say), the scrapers wait longer, because that is usually a
  page that didn't load properly: the same bouts must be missing on 3 runs
  in a row over at least 48 hours. Then they are cancelled like any other
  pulled bout. Until then they show "Off the card for now".
- **While the card is on** (ONE: its day; UFC: the first 12 hours): nothing
  is cancelled. The pages change by the hour then.
- **After the card:** a bout that is not among the results is cancelled on
  the first run that sees the results (ONE: the day after; UFC: 12 hours
  after the start).
- **If the scrapers couldn't be sure** (see the yellow notes below), the
  database's safety net still applies as before: refunded once the card has
  started and the bout has been off it for 3 days, and in any case 10 days
  after the start. A bout that is "off the card for now" counts as off for
  this from the first run that missed it.

*A whole card that disappears*

A card that hasn't started and is no longer on onefc.com's events page (or
ESPN's calendar) is kept, and looked up directly: its own page on onefc.com,
or ESPN's results for its day.

- Still there: nothing changes, it keeps taking picks, and the run shows a
  yellow note "card not on the events page" / "card not on the calendar"
  every time. If you know the event is off, there is still nothing to do:
  its picks are refunded 10 days after its date at the latest.
- Not there either: the card is shown as "off the schedule for now" and
  takes no new picks (yellow note "card no longer listed", once). After 3
  such runs in a row over at least 48 hours it is declared cancelled: every
  open bout becomes "Bout cancelled — picks refunded" (blue note "card
  cancelled"). Listed again before that: nothing happened. Listed again
  after that: its bouts come back as new bouts, the refunds stand.
- A postponed card that keeps its address just changes its date. Every bout
  keeps its key and its picks.

*Notes in the run's log (GitHub Actions)*

- Blue "bout cancelled" / "bouts cancelled" / "card cancelled": the scrapers
  marked something as cancelled; the picks on it are refunded. For the
  record only.
- Blue "cancelled bout booked again": two fighters whose bout was cancelled
  on an earlier card are on a new card with the same name (two "UFC Fight
  Night"s, say). The new bout was given a key of its own, so it takes
  picks; the old refunds stand. For the record only.
- Yellow "read not trusted": half or more of a card's bouts were missing at
  once. That is far more often a page that didn't load properly than a real
  change, so nothing was cancelled on that run. The missing bouts show "Off
  the card for now" until a run finds them again. If the same bouts are
  still missing on 3 runs in a row over at least 48 hours, the scrapers
  believe it after all and cancel them (blue "bout cancelled"), and the
  yellow notes stop. So this note for the same card on two or three runs in
  a row is in order, and there is nothing to do. The note itself says how
  many runs in a row it has been.
  A note that says "none of the saved card is there" is a little
  different: the page showed a card, but not one bout of the card we saved.
  That run counts for nothing. From the next run on, the bouts the page
  showed are part of the saved card, and the old ones follow the 3-runs
  rule above. Only if this very note comes again for the same card does the
  page reader need a look; the picks are safe meanwhile, and the safety net
  above refunds what is left after the card.
- Yellow "bouts not cancelled": after a card, more bouts were missing from
  the results than can be believed (more than 2 and more than a quarter).
  They are left open; the safety net refunds them 3 days after the card.
- Yellow "card not updated … can't tell whether the card is off": a card
  that left the list could not be looked up in this run (its page didn't
  load, or no page could be read at all). Nothing was counted against it.

**Closing gaps in what players can ask the database (paste `setup.sql` once more)**

The site only ever asks the database for sensible things, but anyone can
send it requests by hand: the key the site uses is in the page source. This
version makes the database itself refuse what the site would never ask.
Paste `supabase/setup.sql` once more (SQL Editor → New query → Run). There
is no one-off file and no `select settle_all();` this time, nothing is
deleted and no balance changes. (Not done the steps above yet? Do those
first, in their order; their `setup.sql` step is this paste.)

What changes:

- **Fan scorecards** are taken only once the event has started (a bout
  that drops off a card after the start can still be scored: on fight day
  one bad read of a page must not shut fans out of a live fight), never
  for a cancelled bout, and only for rounds the fight had (a ONE fight is
  scored as a whole; a fight stopped in round 2 has no round 3). Cards
  saved earlier on a cancelled bout, or for a round the fight didn't
  have, stay in the table but no longer count in the fan vote or the
  Discord feed's "robbery" tag. A card saved before its event started
  (possible before this version) still counts. On the site a turned-down card says why ("Saved on
  this device — scorecards open when the event starts").
- **Hot Takes** can't be deleted once the event has started (before, a take
  that turned out wrong could be deleted in the hours before it was
  graded). Posting a take follows the same rules as a pick: closed at the
  start (or, with only a date, when that day begins), and not on a bout
  that is off its card. You can't report your own take.
- **Usernames:** a name that is another account's username-and-password
  login can't be taken, even before that account has saved it. Signing in
  was never at risk: the sign-in form turns the name into the hidden login
  address and the password decides; the shown username plays no part.
- **Picks** are refused on a bout the sync job has never found on its card
  (the site already showed it closed).
- **A rematch under an old key:** if the same two fighters meet again on a
  later card with the same name (two "UFC Fight Night"s) after the first
  card has left the data files, the rematch can get the first bout's key.
  Before this version the rematch's result would have settled the first
  fight's picks *again* (and graded its Hot Takes again). Now those picks
  and takes stay as they were. The rematch
  itself takes no picks on the site's database ("Betting is closed") —
  guests can still pick it.
- **Usernames are public, account ids no longer:** the public key could read
  every account's id and sign-up time from the usernames table; now only
  the usernames.

To check, once, that no username taken before this version is another
account's password login (usually it shows nothing), run:

```sql
select p.username, u.email as password_login_of_another_account
  from public.profiles p
  join auth.users u on lower(u.email) = lower(p.username) || '@users.pickafight.now'
 where u.id <> p.id;
```

If it lists a name, the password account with that login can't save a
username until the other player picks a different one; nothing else is
affected, and you can ask that player to rename.

---

# When picks on a card close

Picks on a card close when its first bout starts. Nothing to do by hand;
this is what the site does and what the yellow notes mean.

- **ONE cards** now close at the start time printed on the event's own
  page on onefc.com, not at 00:00 UTC on the day as before. A Friday Fights
  card in Bangkok closes at 11:30 UTC (18:30 there) instead of 00:00 UTC, so
  picks stay open most of fight day. A page with two cards on it ("ONE
  Friday Fights 181 & The Inner Circle 41") closes at the start of the
  earlier card. A page that gives no time closes at 00:00 UTC, as before.
- **UFC cards** close at the earliest start ESPN gives for the card or any
  of its bouts. A bout listed more than 6 hours before the card is taken
  for a mistake in ESPN's feed and its time is left out ("UFC start time
  not used", yellow). The "card is over" rules (a bout with no winner after
  12 hours, bouts missing from a finished card) still count from ESPN's
  time for the card, not from an earlier first bout.
- **Once a card has closed it stays closed**, whatever the page says later.
  Only a card moved to another day gets its new time.
- The same moment is sent to the database, where it also decides when
  scorecards open and starts the 14 days for corrected results and the
  10-day refund rule. A card that had already started when this came in
  keeps the moment it closed at, so nothing changes for cards already fought.
- **"ONE start time moved"** or **"UFC start time moved"** (yellow, in the
  daily run): the source has changed a card's start by more than 3 hours.
  The new time is used. Check the event page: if the time there is later
  than the real first bout, people could pick a bout that has already begun.
- **"ONE start time not used"**: the page's times don't fit its date, so
  the card closes at 00:00 UTC on its day. The same note comes when a card
  that is no longer on onefc.com's events list (this usually happens on
  fight day) is read again and its page now shows another day, even just
  one day later or earlier: the card keeps its saved day, the page's time
  is not used, and the card closes at 00:00 UTC on its saved day (or at its
  saved start, if that was earlier). Check the date on the event page.
  A card still on the events list whose page moves to another day is taken
  as postponed: it gets the new day and the new time, with no note, and
  picks on it open again until then.
- **"ONE page read the old way"**: the event page had no bout blocks, so
  its bouts were paired by the order of the fighter links. Compare the card
  on the site with onefc.com; the page layout has probably changed.

---

# When the daily run says "Not saved"

Each run saves its work to the repository twice: first the fight data and
the pages (the step "Save data and pages"), and at the end the Discord
feed's memory (the step "Save the Discord feed's memory"). If someone else
changed `main` while the run was working (a merged pull request, an edit
on GitHub), the save puts the run's files on top of that change and tries
again, up to four times. Two things can still stop it, and the run then
turns red:

- **"Not saved — could not push"**: GitHub could not be reached, or `main`
  kept changing. Nothing to do; the next run builds the files again. This
  run does **not** sync the database, settle picks or post to Discord: the
  next run starts from the older files on `main`, and a payout or refund
  made from data that never reached the site can't be taken back (a bout
  this run cancelled and refunded could be back on the site the next day,
  still open). A yellow note "Picks not settled in this run" says so. The
  next run that saves cleanly does all of it. If you see it on every run,
  picks are not being settled in the meantime — ask for help.
- **"Not saved — the branch has a different version"**: while the run was
  working, one of the very files it writes (a data file, a built page) was
  changed on `main` by someone else. The run does not overwrite that change
  and does not try to blend the two versions. Its own version will never be
  on the site, so it does **not** sync the database,
  settle picks or post to Discord: a payout or a refund can't be taken
  back, and it should not be made from data the site never shows. A yellow
  note "Picks not settled in this run" says so. Nothing to do; the next run
  starts from the newest version and does all of it. If you see it on every
  run, something else is writing those files and picks are not being
  settled in the meantime — ask for help.

**If the step that failed was "Save the Discord feed's memory"** (either
message): the data, the pages and the picks are fine. But this run's
Discord posts were sent and the feed could not write down that it sent
them, so the next run posts the same cards and results once more. There
is nothing to do and no way to take the repeat back; it happens once and
then stops. A yellow note "Discord posts may repeat once" marks such a run.

The job never force-pushes, so it cannot remove anyone's commits from `main`.

---

# Preview pages and search engines

Every daily run writes, besides the app page:

- `previews/<card>.html` — one page per card, with every bout;
- `previews/fights/<fighter>-vs-<fighter>-prediction.html` — a page for
  the main event and the co-main event of each upcoming card;
- `previews/index.html` — the list of all previews;
- `sitemap.xml` and `robots.txt` — for search engines.

Nothing here needs doing by hand day to day.

**A page keeps its address for good (nothing to do by hand)**

A page gets its address the first time it is written, from the card's title
(or the two fighters' names), and keeps it from then on — also when the card
is renamed (a new opponent in the headline, a subtitle added) or a name is
spelled differently. The addresses are remembered in
`data/preview_pages.json`, which the daily run saves with the data. Do not
edit or delete that file. If it is ever lost, the cards that are in the data
files get the address their title gives them again (the same one, unless
they were renamed). No page is deleted, but a page can be written over: an
older card's page whose title a new card has too (a rematch, say) then
shows the new card. So if it is lost, restore it from its history the same
way as a damaged one (below) rather than letting the run start afresh.

Two cards with the same title get one page each: the second one's address
has its date added (`ufc-fight-night-2027-01-16.html`).

**Pages stay after the card**

A link to a preview page that was shared once (on Discord, in a search
result) keeps working:

- When a card is over, its pages stay and show the results. A bout that was
  cancelled keeps its page, which says "Bout cancelled"; a bout off the card
  for now says so.
- A card that was called off says "Cancelled", one the source no longer
  lists says "Off the schedule for now".
- Two weeks after its date a card leaves the data file. Its pages stay, built
  from a copy of the finished card kept in `data/preview_pages.json` (that
  file grows by a few kilobytes per card — about a megabyte a year).
- A card that disappears from the data before it is over is left exactly as
  it was, and the run shows a yellow note **"Preview page left as it was"**
  once. If the card comes back, nothing happened. If it is still gone two
  weeks after its date (or two weeks after it disappeared, for a card
  without a date), its page and its matchup pages become small pages that
  send visitors on to the list of all previews, and leave the sitemap.
- A red run with the error **"Preview page memory damaged"** (and a yellow
  note **"Preview page memory unreadable"** in the previews step) means
  `data/preview_pages.json` was damaged (edited by hand, say). Everything
  else in the run still works: the data is saved, picks are settled and
  Discord posts as usual. The daily run then leaves that file exactly as it
  is, writes no preview page at all, and
  leaves every preview page that is already there, the list of previews and
  `sitemap.xml` alone too. So meanwhile results do not show on the preview
  pages, a new card gets no preview page yet, and the homepage and Discord
  posts link the list of all previews instead of a card's own page (a
  Discord post made then keeps that link). The run is red and the note comes
  back on every run until the file is fixed. Meanwhile the copies of cards
  that finish are kept in `data/preview_pages_held.json` (do not edit or
  delete it; it goes by itself after the restore). To fix it
  on GitHub: open `data/preview_pages.json` → **History**, open the last
  version before the damage → **Raw**, select all and copy. Then go back to
  the file, click the pencil (Edit), select all, paste, and **Commit
  changes**. (The daily runs do not change the file while it is damaged, so
  that version is still the right one.) The next run carries on from there:
  it brings every page up to date, gives the new cards their pages, and
  takes the kept copies over. Restore it soon all the same: until then no
  result and no new card shows on the preview pages.

**Once, by hand: tell Google about the site**

1. Open https://search.google.com/search-console and sign in with the Google
   account you want to own the site's search data.
2. **Add property → Domain**, type `pickafight.now`. Google shows a TXT
   record; add it in your domain's DNS settings (where you bought the
   domain) and press **Verify**. It can take an hour to be seen.
3. In the new property: **Sitemaps** → enter `sitemap.xml` → **Submit**.
   Google reads it again by itself from then on; `robots.txt` also points
   to it, so other search engines find it too.
4. Optional: https://www.bing.com/webmasters → **Import from Google Search
   Console** does the same for Bing.

**Once, by hand: check the GitHub Pages settings**

In the repository: **Settings → Pages**. "Custom domain" must say
`pickafight.now` (the run also writes it into the `CNAME` file), and
**Enforce HTTPS** must be ticked, so every page is reached at its one
`https://pickafight.now/...` address. If people may type
`www.pickafight.now`, add a DNS record at your domain: `www` as a CNAME to
`<your GitHub user name>.github.io` — GitHub then sends www visitors to the
plain address.

**If you change `site_url` in `site_config.json`**

Every page, its canonical address, the sitemap and `robots.txt` follow on the
next run. Search engines treat the new domain as a new site: add it in
Search Console as above and submit its sitemap.
