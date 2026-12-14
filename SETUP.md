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
  number), so it is not announced again when it is renamed. If the feed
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
  for 3 days, and in any case 10 days after the start.
- A bout that is in the database twice with the two fighters swapped (from
  before fights kept their key, see below): the picks on the older listing
  are settled on the real result, automatically.
- A bout that has left its card takes no new picks ("This bout is no longer
  on the card").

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
  its key. Nothing to do, as long as it really is the same card.
- A yellow note "fight key already in use" means a new bout would have got
  the key of another fight and was given a different one. **One or two of
  them** are as it should be (the same two fighters meeting again on a card
  with the same name, such as two "UFC Fight Night"s): nothing to do, it is
  only said so it can be found later.
  **Many of them for one card in the same run** are something else: the card
  was most likely saved before at another address and could not be
  recognised (its day changed too, or most of its bouts did). Its bouts now
  have second keys and the picks made so far are on the first ones. They are
  refunded when the card starts (the safety net above), not lost — but to
  settle them on the results instead, a remap like step 2 has to run before
  the card starts. Pass the run's log on to whoever looks after the code.

**A card stays in the data file until it is over**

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
- A card that hasn't started and that the source no longer lists at all
  (called off, or moved) is taken off the site, as before, and the run shows
  a yellow note "card no longer listed", once. Picks on it are refunded 10
  days after its date. If it is listed again later it comes back as a new
  card — usually with the same keys, but not if a name or the corners
  changed while it was away.

One thing the keys still can't do: a single bout that drops off its card
for a run (the page or feed leaves it out) and then comes back is seen as
new. If its names or corners had changed since it was first seen, it comes
back under a new key and the picks made before are refunded by the safety
net above.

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
  kept changing. Nothing to do; the next run builds the files again. The
  rest of the run still happened with the fresh data: the database was
  synced and picks were settled. Only the Discord post waits for the next
  run that saves cleanly, so that a results post never links to a site that
  does not show the results yet.
- **"Not saved — the branch has a different version"**: while the run was
  working, one of the very files it writes (a data file, a built page) was
  changed on `main` by someone else. The run does not overwrite that change
  and does not try to blend the two versions. Its own version will never be
  on the site, so in this one case it also does **not** sync the database,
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
