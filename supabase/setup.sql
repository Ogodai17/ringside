-- Pick A Fight — database setup (Supabase)
-- Paste this whole file into Supabase → SQL Editor → Run. Safe to run again.
--
-- ┌─ UPGRADING a database that already has picks? READ THIS FIRST ──────────┐
-- │ From this version on, settle_all() refunds every pick that is still     │
-- │ pending 10 days after its fight, and a refund can't be taken back.      │
-- │ Picks stuck on bouts the scraper renamed are meant to be settled on the │
-- │ real result instead. So the first time, BEFORE pasting this file:       │
-- │   1. run supabase/oneoff/2026-12-01-count-stranded-picks.sql   (look)   │
-- │   2. run supabase/oneoff/2026-12-02-remap-renamed-bouts.sql    (repair) │
-- │   3. paste this file, then run:   select settle_all();                  │
-- │ Pasted this file first? Run step 2 right now. The sync job calls        │
-- │ settle_all() at least once a day, and on every push to main.            │
-- └─────────────────────────────────────────────────────────────────────────┘
--
-- (Done the box above already? Then pasting this file is all.)
-- This version also settles picks again when a result is corrected (see
-- "Results that change" and settle_all below); SETUP.md, "When a result is
-- corrected", says what players see. The paste ends by showing a list:
-- usually empty. If it lists picks (settled before this version on a result
-- that was corrected since, like ONE Friday Fights 180), read SETUP.md,
-- "Picks settled before a correction".
--
-- What lives here
--   profiles    public usernames (one per account)
--   accounts    each player's Chang balance + daily top-up
--   fights      fight list, odds, start times and results — written ONLY by
--               the GitHub sync job (secret key), readable by everyone
--   picks       every pick; created only through place_pick(), settled only
--               by settle_all() — players can't edit balances or results
--   fan_scores  People's Scorecard (one card per account per fight)
--   leagues     private groups with invite codes + weekly / all-time tables
--   takes       Hot Takes: one per player per fight, upvotes, graded after the result
--   settlement_log  every settlement, refund and correction, one row per pick
--               each time; only the sync job's secret key can read it
--
-- Visitors use the public publishable key. Row Level Security is on for every
-- table; writes happen only through the functions below.

-- ───────────────────────── tables ─────────────────────────
create table if not exists public.profiles (
  id         uuid primary key references auth.users (id) on delete cascade,
  username   text not null check (username ~ '^[A-Za-z0-9_]{3,20}$'),
  created_at timestamptz not null default now()
);
create unique index if not exists profiles_username_lower on public.profiles (lower(username));

create table if not exists public.accounts (
  user_id    uuid primary key references auth.users (id) on delete cascade,
  balance    integer not null default 5000 check (balance >= 0),
  last_topup date,
  created_at timestamptz not null default now()
);

create table if not exists public.fights (
  fight_key     text primary key check (fight_key ~ '^f[0-9a-z]{1,15}$'),
  promotion     text not null,
  event_name    text not null,
  event_date    date,
  starts_at     timestamptz,          -- betting locks at this time
  fighter_a     text not null,
  fighter_b     text not null,
  discipline    text not null default 'mma',
  rounds        smallint not null default 3 check (rounds in (3, 5)),
  odds_a        numeric(6,2) not null check (odds_a > 1),
  odds_b        numeric(6,2) not null check (odds_b > 1),
  result_winner text check (result_winner in ('a', 'b', 'draw', 'void')),  -- void = bout cancelled
  result_method text,                  -- 'KO/TKO' | 'Submission' | 'Decision' | null (unknown)
  result_round  smallint,
  result_finish boolean,               -- true = stopped early, false = went the distance
  updated_at    timestamptz not null default now(),   -- last time anything but last_seen_at changed
  last_seen_at  timestamptz,           -- last time the sync job found this bout in the scraped cards
  result_changed_at timestamptz,       -- last time the result (winner, method, round or finish) changed
  result_from   text                   -- the result was copied from this listing (flipped_twin); empty = its own
);
-- Re-runs: older setups don't have these columns yet. last_seen_at stays
-- empty on bouts the sync job never lists again, and settle_all() treats
-- empty as "unknown". result_changed_at stays empty until a result changes
-- after this version is pasted (fights_stamp below fills it in).
alter table public.fights add column if not exists last_seen_at timestamptz;
alter table public.fights add column if not exists result_changed_at timestamptz;
alter table public.fights add column if not exists result_from text;

create table if not exists public.picks (
  id         bigint generated always as identity primary key,
  user_id    uuid not null references auth.users (id) on delete cascade,
  fight_key  text not null references public.fights (fight_key) on delete cascade,
  market     text not null check (market in ('winner', 'method', 'round', 'distance')),
  selection  text not null,
  odds       numeric(6,2) not null,
  stake      integer not null check (stake > 0),
  status     text not null default 'pending' check (status in ('pending', 'won', 'lost', 'void')),
  payout     integer not null default 0,
  created_at timestamptz not null default now(),
  settled_at timestamptz               -- when it was FIRST settled (a correction later doesn't move it)
);
create index if not exists picks_user on public.picks (user_id, created_at desc);
create index if not exists picks_pending on public.picks (fight_key) where status = 'pending';
-- What a settled pick remembers, so a result that is corrected later can be
-- settled again (settle_all, "corrections"). Empty on picks that are still
-- pending. Picks settled before this version are filled in further down.
--   settled_by     'result' = settled on the fight's result (a draw or No
--                  Contest refund included); 'sweep' = refunded by the
--                  safety net because no result came. A sweep refund is final.
--   judged_*       the result it was settled on, as the fights row had it then
--   credited       how much settlement has really added to the balance for
--                  it so far (stake back + winnings, minus anything taken back
--                  by a correction). Usually equal to payout; less when a
--                  balance was too low to take a correction back in full.
--   corrected_at   the last time a correction changed it
alter table public.picks add column if not exists settled_by    text;
alter table public.picks add column if not exists judged_winner text;
alter table public.picks add column if not exists judged_method text;
alter table public.picks add column if not exists judged_round  smallint;
alter table public.picks add column if not exists judged_finish boolean;
alter table public.picks add column if not exists credited      bigint;
alter table public.picks add column if not exists corrected_at  timestamptz;
alter table public.picks drop constraint if exists picks_settled_by_check;
alter table public.picks add constraint picks_settled_by_check check (settled_by in ('result', 'sweep'));

create table if not exists public.fan_scores (
  fight_key  text not null check (fight_key ~ '^f[0-9a-z]{1,15}$'),
  round      smallint not null check (round between 0 and 5),   -- 0 = whole-fight verdict (ONE)
  user_id    uuid not null references auth.users (id) on delete cascade,
  pick       text not null,
  updated_at timestamptz not null default now(),
  primary key (fight_key, round, user_id)
);

-- ───────────────────────── security ─────────────────────────
-- Re-runs: older setups only allowed a/b/draw (void = bout cancelled, picks refunded)
alter table public.fights drop constraint if exists fights_result_winner_check;
alter table public.fights add constraint fights_result_winner_check
  check (result_winner in ('a', 'b', 'draw', 'void'));

alter table public.profiles   enable row level security;
alter table public.accounts   enable row level security;
alter table public.fights     enable row level security;
alter table public.picks      enable row level security;
alter table public.fan_scores enable row level security;

revoke all on public.profiles, public.accounts, public.fights, public.picks, public.fan_scores
  from anon, authenticated;
-- Usernames are public — only the name: not the account id behind it, nor
-- when it was made. (Nothing on the site reads this table directly; the
-- leaderboard, leagues and Hot Takes go through the functions below.)
grant select (username) on public.profiles to anon, authenticated;
grant select on public.fights   to anon, authenticated;     -- fight list is public
grant select on public.accounts to authenticated;           -- own row only (policy below)
grant select on public.picks    to authenticated;           -- own rows only (policy below)

drop policy if exists "usernames are public" on public.profiles;
create policy "usernames are public" on public.profiles for select using (true);
drop policy if exists "fights are public" on public.fights;
create policy "fights are public" on public.fights for select using (true);
drop policy if exists "see own account" on public.accounts;
create policy "see own account" on public.accounts for select to authenticated using (user_id = auth.uid());
drop policy if exists "see own picks" on public.picks;
create policy "see own picks" on public.picks for select to authenticated using (user_id = auth.uid());

-- ───────────────────────── player functions ─────────────────────────
-- Creates the 5,000 Chang account on first sign-in; returns balance + username.
create or replace function public.my_account()
returns table (balance integer, username text, last_topup date)
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  insert into accounts (user_id) values (auth.uid()) on conflict do nothing;
  return query
    select a.balance, p.username, a.last_topup
    from accounts a left join profiles p on p.id = a.user_id
    where a.user_id = auth.uid();
end $$;

-- Username + password accounts sign in with a hidden login address built from
-- the username (<name>@users.pickafight.now, never emailed). Their username is
-- their login, so it must match that address and can't be changed later.
create or replace function public.password_login_name()
returns text
language sql stable security definer set search_path = public, auth as $$
  select case when u.email like '%@users.pickafight.now'
              then split_part(u.email, '@', 1) end
  from auth.users u where u.id = auth.uid();
$$;

create or replace function public.set_username(p_name text)
returns text
language plpgsql security definer set search_path = public as $$
declare login text;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  if p_name is null or p_name !~ '^[A-Za-z0-9_]{3,20}$' then
    raise exception 'Usernames are 3-20 letters, numbers or underscores';
  end if;
  login := password_login_name();
  if login is not null and lower(p_name) <> lower(login) then
    raise exception 'Password accounts keep the username they signed up with';
  end if;
  if exists (select 1 from profiles where lower(username) = lower(p_name) and id <> auth.uid()) then
    raise exception 'That username is taken';
  end if;
  -- A name that is ANOTHER account's password login is taken too, even if
  -- that account hasn't saved its username yet (it does so on its first
  -- sign-in). Otherwise someone could take it first, and that password
  -- account could never have its own name. (Signing in is never affected:
  -- the sign-in form turns the name into the hidden login address and the
  -- password decides; the username shown here plays no part in it.)
  if exists (select 1 from auth.users u
             where lower(u.email) = lower(p_name) || '@users.pickafight.now' and u.id <> auth.uid()) then
    raise exception 'That username is taken';
  end if;
  insert into profiles (id, username) values (auth.uid(), p_name)
  on conflict (id) do update set username = excluded.username;
  return p_name;
exception when unique_violation then
  -- two players asking for the same name at the same moment: the second one
  -- gets the plain answer, not the database's own message
  raise exception 'That username is taken';
end $$;

-- Sign-up form check before creating a password account. Also counts names
-- already used as a password login, even if that account never saved a profile.
create or replace function public.username_available(p_name text)
returns boolean
language sql stable security definer set search_path = public, auth as $$
  select p_name ~ '^[A-Za-z0-9_]{3,20}$'
     and not exists (select 1 from profiles where lower(username) = lower(p_name))
     and not exists (select 1 from auth.users where lower(email) = lower(p_name) || '@users.pickafight.now');
$$;

-- Odds for every market come from the server, never from the browser.
create or replace function public.market_odds(f public.fights, p_market text, p_selection text)
returns numeric
language plpgsql immutable as $$
declare is_mma boolean := f.discipline in ('mma', 'grappling');
begin
  if p_market = 'winner' then
    if p_selection = 'a' then return f.odds_a; elsif p_selection = 'b' then return f.odds_b; end if;
  elsif p_market = 'method' then
    if p_selection in ('KO/TKO', 'Decision') or (is_mma and p_selection = 'Submission') then
      return case when is_mma then 2.8 else 1.9 end;
    end if;
  elsif p_market = 'round' then
    if p_selection ~ '^[1-5]$' and p_selection::int <= f.rounds then
      return case when f.rounds >= 5 then 5.0 else 3.5 end;
    end if;
  elsif p_market = 'distance' then
    if p_selection in ('yes', 'no') then return 1.9; end if;
  end if;
  raise exception 'invalid pick';
end $$;

-- Is a fight still open for picks and Hot Takes? Empty (null) = open.
-- Otherwise why not:
--   'closed'    it has a result (a cancelled bout too), or it has started:
--               its start time has passed, or — with only a date — that
--               date has begun (midnight UTC), as on the site.
--   'off_card'  the sync job has stopped finding it (dropped from its card,
--               or listed again under another key): nothing placed on it
--               now could be settled, only refunded when the card starts —
--               a free place to park Chang. "Stopped finding" = a later sync
--               stamped other bouts and not this one. A bout the sync job
--               has never stamped counts as the oldest stamp of all: once
--               any bout carries a stamp, the sync job stamps every bout
--               that is on its card, so a never-stamped one is not on its
--               card (for example a bout that was already off its card the
--               first time it was synced). Compared with the newest stamp,
--               not the clock, so a sync that isn't running closes nothing,
--               and before the first stamped sync nothing is off the card.
-- place_pick, post_take, delete_take and submit_score all ask this, so the
-- rules can't drift apart.
create or replace function public.fight_closed(f public.fights)
returns text
language sql stable set search_path = public as $$
  select case
    when f.result_winner is not null or (f.starts_at is not null and now() >= f.starts_at)
         or (f.starts_at is null and f.event_date is not null and current_date >= f.event_date) then 'closed'
    when coalesce(f.last_seen_at, '-infinity') < (select max(g.last_seen_at) from fights g) then 'off_card'
  end;
$$;

create or replace function public.place_pick(p_fight text, p_market text, p_selection text, p_stake integer)
returns table (pick_id bigint, balance integer, odds numeric)
language plpgsql security definer set search_path = public as $$
declare f fights; o numeric; b integer; new_id bigint;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  select * into f from fights where fight_key = p_fight;
  if not found then raise exception 'unknown fight'; end if;
  if fight_closed(f) = 'closed' then
    raise exception 'Betting is closed for this fight';
  end if;
  if fight_closed(f) = 'off_card' then
    raise exception 'This bout is no longer on the card';
  end if;
  if p_stake is null or p_stake < 1 then raise exception 'invalid stake'; end if;
  o := market_odds(f, p_market, p_selection);
  insert into accounts (user_id) values (auth.uid()) on conflict do nothing;
  update accounts set balance = accounts.balance - p_stake
    where user_id = auth.uid() and accounts.balance >= p_stake
    returning accounts.balance into b;
  if not found then raise exception 'Not enough Chang'; end if;
  insert into picks (user_id, fight_key, market, selection, odds, stake)
    values (auth.uid(), p_fight, p_market, p_selection, o, p_stake)
    returning id into new_id;
  return query select new_id, b, o;
end $$;

create or replace function public.claim_topup()
returns integer
language plpgsql security definer set search_path = public as $$
declare b integer;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  update accounts set balance = accounts.balance + 300, last_topup = current_date
    where user_id = auth.uid() and accounts.balance < 300
      and (last_topup is null or last_topup < current_date)
    returning accounts.balance into b;
  if not found then raise exception 'No top-up available right now'; end if;
  return b;
end $$;

-- Public leaderboard: usernames and balances only.
create or replace function public.leaderboard(p_limit integer default 25)
returns table (username text, balance integer, won bigint, settled bigint)
language sql stable security definer set search_path = public as $$
  select p.username, a.balance,
         count(*) filter (where k.status = 'won'),
         count(*) filter (where k.status in ('won', 'lost'))
  from accounts a
  join profiles p on p.id = a.user_id
  left join picks k on k.user_id = a.user_id
  group by p.username, a.balance
  order by a.balance desc, p.username
  limit least(greatest(p_limit, 1), 100);
$$;

-- ───────────────────────── People's Scorecard ─────────────────────────
-- Round picks: a108 a109 even b109 b108. Verdict (round 0): a1 a2 a3 b1 b2 b3
-- (close / clear / dominant) or draw. 'clear' removes your pick.
-- Which cards count for a fight, the same way the site offers them: a ONE
-- fight is scored as a whole (round 0 only); any other fight round by round,
-- from 1 to its scheduled rounds — and only up to the round it ended in when
-- it was stopped early (any result with a round that isn't a decision). A
-- cancelled bout has nothing to score.
create or replace function public.fan_score_counts(f public.fights, p_round integer)
returns boolean
language sql stable as $$
  select coalesce(f.result_winner is distinct from 'void'
    and case when f.promotion = 'ONE' then p_round = 0
             else p_round between 1 and case when f.result_round is not null
                                                  and f.result_method is distinct from 'Decision'
                                             then least(f.result_round, f.rounds) else f.rounds end
        end, false);
$$;

-- Scoring opens when the event starts (or the fight has a result), as the
-- site shows it, never for a cancelled bout, and only for rounds the fight
-- had. Unlike picks, a started bout that is off its card in the latest sync
-- still takes cards on purpose: on fight day one bad read of the page can
-- mark a live bout "missing", and fans watching it must not be shut out. A
-- bout that never took place gets no result, so its cards never make a
-- decision look like a robbery in the Discord feed.
-- 'clear' (taking back your own card for a round) always works.
drop function if exists public.submit_score(text, int, uuid, text);
create or replace function public.submit_score(p_fight text, p_round int, p_pick text)
returns void
language plpgsql security definer set search_path = public as $$
declare f fights;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  if p_round = 0 then
    if p_pick is null or p_pick not in ('a1','a2','a3','b1','b2','b3','draw','clear') then raise exception 'invalid verdict'; end if;
  elsif p_round between 1 and 5 then
    if p_pick is null or p_pick not in ('a108','a109','even','b109','b108','clear') then raise exception 'invalid round score'; end if;
  else
    raise exception 'invalid round';
  end if;
  if p_pick = 'clear' then
    delete from fan_scores where fight_key = p_fight and round = p_round and user_id = auth.uid();
    return;
  end if;
  select * into f from fights where fight_key = p_fight;
  if not found then raise exception 'unknown fight'; end if;
  if f.result_winner = 'void' then raise exception 'This bout was cancelled, so there is nothing to score'; end if;
  if fight_closed(f) is distinct from 'closed' then raise exception 'Scorecards open when the event starts'; end if;
  if not fan_score_counts(f, p_round) then
    raise exception '%', case when f.promotion = 'ONE' then 'This fight is scored as a whole, not round by round'
                              else 'This fight has no round ' || p_round end;
  end if;
  insert into fan_scores (fight_key, round, user_id, pick) values (p_fight, p_round, auth.uid(), p_pick)
  on conflict (fight_key, round, user_id) do update set pick = excluded.pick, updated_at = now();
end $$;

-- The two fan-vote readers count only cards that fan_score_counts() accepts,
-- so cards on a cancelled bout, or for a round the fight didn't have (also
-- one a later result shows it never reached), are left out, whenever they
-- were saved. Cards saved before the start (only possible before this
-- version) still count. Nothing is deleted.
create or replace function public.score_summary(p_fights text[])
returns table (fight_key text, round smallint, pick text, n bigint)
language sql stable security definer set search_path = public as $$
  select s.fight_key, s.round, s.pick, count(*)
  from fan_scores s join fights f on f.fight_key = s.fight_key
  where s.fight_key = any (p_fights[1:100]) and fan_score_counts(f, s.round)
  group by 1, 2, 3;
$$;

create or replace function public.fan_verdicts(p_fights text[])
returns table (fight_key text, winner text, n bigint)
language sql stable security definer set search_path = public as $$
  with per as (
    select s.fight_key, s.user_id,
      sum(case s.pick when 'a108' then 10 when 'a109' then 10 when 'even' then 10
                      when 'b109' then 9  when 'b108' then 8 end) filter (where s.round > 0) as pa,
      sum(case s.pick when 'b108' then 10 when 'b109' then 10 when 'even' then 10
                      when 'a109' then 9  when 'a108' then 8 end) filter (where s.round > 0) as pb,
      count(*) filter (where s.round > 0) as rounds_scored,
      max(s.pick) filter (where s.round = 0) as verdict
    from fan_scores s join fights f on f.fight_key = s.fight_key
    where s.fight_key = any (p_fights[1:100]) and fan_score_counts(f, s.round)
    group by 1, 2
  )
  select fight_key,
         case when verdict is not null then
                case when verdict like 'a%' then 'a' when verdict like 'b%' then 'b' else 'draw' end
              when pa > pb then 'a' when pb > pa then 'b' else 'draw' end,
         count(*)
  from per
  where verdict is not null or rounds_scored >= 2
  group by 1, 2;
$$;

-- ───────────────────────── settlement (sync job only) ─────────────────────────
-- Is t the same bout as o, listed the other way round? Same card (promotion,
-- event name and date), same two names, corners swapped. The feeds do this
-- now and then (four bouts in the first six weeks, three of them UFC). Until
-- December 2026 every such swap made a new fight_key: the result landed on
-- the new row while the early picks sat on the old one. The scrapers now
-- keep a bout's key and which fighter is "a" when the corners are swapped
-- (scraper/fight_identity.py), so no new twins are made; this stays for the
-- rows from before, and as a net should a swap ever slip through. The date
-- is part of the test because every UFC Fight Night is called "UFC Fight
-- Night" — a rematch months later is not the same bout.
create or replace function public.flipped_twin(o public.fights, t public.fights)
returns boolean
language sql immutable as $$
  select t.fight_key <> o.fight_key
     and t.promotion = o.promotion and t.event_name = o.event_name
     and t.event_date is not distinct from o.event_date
     and t.fighter_a = o.fighter_b and t.fighter_b = o.fighter_a;
$$;

-- Safety net: is this fight past the point where a result can still settle
-- what's pending on it? settle_all() refunds picks left on such a fight, so a
-- bout that was dropped, renamed, moved or never given a result can't hold a
-- stake forever.
--
-- Never true before the stored start time. Until then a bout that looks gone
-- may only be missing from one bad scrape, betting on it is still open, and a
-- refund can't be taken back — so a dropped bout's stake comes back when its
-- card starts, not earlier.
--   Rule 1  10 days after the start: nothing more is coming, whatever the
--           scraped cards say. The only rule for rows from before
--           last_seen_at existed (empty).
--   Rule 2  The start has passed, the sync job hasn't found the bout for
--           3 days, and it found another bout of the same card (same
--           promotion, event name and date) within the last day. That last
--           part tells "this bout left the card" from "the scraper is down"
--           or "the whole event went missing": then nothing on the card is
--           fresh, and only rule 1 applies.
--           Not for a bout that is on the card the other way round
--           (flipped_twin): it didn't leave, it was re-keyed. settle_all()
--           gives it its twin's result; only rule 1 gives up on it.
-- A fight with no date at all counts its 10 days from when it was last found;
-- p_made (when the pick or take was made) is the clock only if it never was.
--
-- What rule 2 no longer has to catch: a bout whose NAME was respelled. It
-- used to get a new key, which looked exactly like a dropped bout plus a new
-- one (six bouts in the first six weeks, all ONE), and its picks were
-- refunded although the fight got a real result. Since December 2026 a fight
-- keeps the key it was first given — the scrapers recognise it by who is
-- fighting, not by spelling, and save the key with it in the data files
-- (scraper/fight_identity.py) — so those picks stay put and are settled on
-- the result.
-- What rule 2 still refunds, on purpose: a bout that really left its card;
-- a bout whose opponent was replaced (a different fight, which gets a new
-- key); and the rare bout the scrapers could not be sure about (both names
-- changed at once, or two bouts it could be). There they take the careful
-- side and treat it as a new bout, and the run's log says so. Refunded,
-- never lost — but a refund can't be turned back into a pick afterwards, so
-- settling such a bout on its result instead needs a repair like
-- supabase/oneoff/2026-12-02-remap-renamed-bouts.sql before the card starts.
create or replace function public.fight_expired(f public.fights, p_made timestamptz)
returns boolean
language plpgsql stable set search_path = public as $$
declare starts timestamptz := coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC');
begin
  if coalesce(starts, f.last_seen_at, p_made) < now() - interval '10 days' then return true; end if;
  if starts is null or starts > now() then return false; end if;
  if f.last_seen_at is null or f.last_seen_at >= now() - interval '3 days' then return false; end if;
  if exists (select 1 from fights g where flipped_twin(f, g)) then return false; end if;
  return exists (
    select 1 from fights g
    where g.promotion = f.promotion and g.event_name = f.event_name
      and g.event_date is not distinct from f.event_date
      and g.last_seen_at > now() - interval '1 day');
end $$;

-- ── Results that change ──
-- Sources correct results now and then: a winner swapped (ONE Friday Fights
-- 180, Caliskan v Onodera, was first written the wrong way round), a method
-- or round put right, a win overturned to a No Contest, a method that was
-- unknown filled in later. fights_stamp() notes WHEN a result really
-- changed (result_changed_at), so settle_all() can settle the picks on it
-- again (see "corrections" in settle_all). An upsert that writes the same
-- values again changes nothing, so it stamps nothing. It also keeps
-- updated_at honest: the time anything but the daily "seen" stamp changed.
create or replace function public.fights_stamp()
returns trigger
language plpgsql set search_path = public as $$
begin
  if tg_op = 'INSERT' then
    if new.result_winner is not null then new.result_changed_at := now(); end if;
    return new;
  end if;
  if (new.result_winner, new.result_method, new.result_round, new.result_finish)
     is distinct from (old.result_winner, old.result_method, old.result_round, old.result_finish) then
    new.result_changed_at := now();
    -- A result written by anyone but settle_all()'s twin copy (below) is the
    -- row's own result from then on, so a later change on the twin no
    -- longer overwrites it.
    if new.result_from is not distinct from old.result_from
       and coalesce(current_setting('paf.twin_copy', true), '') <> 'on' then
      new.result_from := null;
    end if;
  end if;
  if to_jsonb(new) - 'last_seen_at' - 'updated_at' - 'result_changed_at'
     is distinct from to_jsonb(old) - 'last_seen_at' - 'updated_at' - 'result_changed_at' then
    new.updated_at := now();
  else
    new.updated_at := old.updated_at;
  end if;
  return new;
end $$;
drop trigger if exists fights_stamp on public.fights;
create trigger fights_stamp before insert or update on public.fights
  for each row execute function public.fights_stamp();

-- Is a changed result one settle_all() may act on? correction_window():
-- the change came within 14 days of the fight's start — the same 14 days
-- the scrapers keep a finished card and read it again. After that a
-- settled pick stays as it is. No start date at all: never.
-- correction_ready() adds: the change has stood for 12 hours. A result
-- that flips back and forth (a source mistake put right the same day, a
-- page read half-loaded) is then only acted on once it has settled down:
-- every new change starts the 12 hours again.
-- Which one applies (settle_all, "corrections"): a correction that PAYS OUT
-- waits the 12 hours (correction_ready). One that TAKES winnings BACK does
-- not wait (correction_window): the site shows the corrected result as soon
-- as it is synced, and a player who sees the clawback coming could
-- otherwise spend the winnings first, where they can't be taken back.
-- The FIRST result on a fight is not held back: picks settle at once, as
-- they always have.
create or replace function public.correction_window(f public.fights)
returns boolean
language sql stable as $$
  select coalesce(f.result_changed_at <= coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC')
                                         + interval '14 days', false);
$$;
create or replace function public.correction_ready(f public.fights)
returns boolean
language sql stable as $$
  select correction_window(f) and coalesce(f.result_changed_at <= now() - interval '12 hours', false);
$$;

-- Was this pick settled on THIS fight, the one the row describes now? A
-- pick is settled after its fight has started, so it was — unless the row's
-- start has since moved more than a day past the moment the pick was
-- settled. That happens when the same two fighters meet again on a later
-- card with the same name (every UFC Fight Night is called "UFC Fight
-- Night") after the first card has left the data files: the rematch can
-- then be given the old bout's key, the sync job moves the row to the new
-- date, and the row keeps the first fight's result (so place_pick says
-- "Betting is closed" — no pick can be made on the rematch). When the
-- rematch's result is written, that is NOT a correction of the first
-- fight: the picks settled on the first fight stay as they are.
create or replace function public.settled_on_this_fight(p public.picks, f public.fights)
returns boolean
language sql stable as $$
  select coalesce(p.settled_at >= coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC') - interval '1 day',
                  false);
$$;

-- What a pick is worth on a result: 'won', 'lost', 'void' (refund) or null
-- (the result doesn't say enough yet). The ONE place these rules live: the
-- first settlement and every correction both use it.
--   winner    settles on any result; a draw or No Contest refunds it
--   method / round / distance   settle once the finish type is known;
--             a finish of unknown type refunds method picks
--   a cancelled bout ('void') refunds every market
create or replace function public.pick_outcome(p_market text, p_selection text,
                                               w text, m text, r smallint, fin boolean)
returns text
language plpgsql immutable as $$
begin
  if w is null then return null; end if;
  if w = 'void' then return 'void'; end if;
  if p_market = 'winner' then
    return case when w = 'draw' then 'void' when p_selection = w then 'won' else 'lost' end;
  end if;
  if m = 'Draw' or w = 'draw' then return 'void'; end if;
  if p_market = 'method' then
    if m is not null then return case when p_selection = m then 'won' else 'lost' end; end if;
    if fin is true then return 'void'; end if;
  elsif p_market = 'round' then
    if m = 'Decision' or fin is false then return 'lost'; end if;
    if r is not null and (fin is true or m in ('KO/TKO', 'Submission')) then
      return case when p_selection = r::text then 'won' else 'lost' end;
    end if;
  elsif p_market = 'distance' then
    if m = 'Decision' or fin is false then return case when p_selection = 'yes' then 'won' else 'lost' end; end if;
    if fin is true or m in ('KO/TKO', 'Submission') then return case when p_selection = 'no' then 'won' else 'lost' end; end if;
  end if;
  return null;
end $$;

-- What that outcome pays out: a win stake x odds rounded down, a refund the
-- stake, a loss nothing. Worked out in 64 bits and stopped at the 32-bit
-- ceiling of the payout column, so one huge win can never raise "integer
-- out of range" and undo the whole run for everyone.
create or replace function public.pick_payout(p_outcome text, p_stake integer, p_odds numeric)
returns bigint
language sql immutable as $$
  select case p_outcome when 'won'  then least(floor(p_stake * p_odds), 2147483647)::bigint
                        when 'void' then p_stake::bigint
                        else 0::bigint end;
$$;

-- Adds p_change (negative = takes away) to a player's balance and returns
-- how much it really moved. The balance never goes below 0 and never above
-- the 32-bit ceiling: a correction that takes winnings back from a player
-- who has already spent them takes what is there, and the rest (the
-- "shortfall") is written in the settlement log and not chased.
create or replace function public.move_balance(p_user uuid, p_change bigint)
returns bigint
language plpgsql set search_path = public as $$
declare was bigint; now_ bigint;
begin
  if p_change = 0 then return 0; end if;
  select balance into was from accounts where user_id = p_user for update;
  if not found then return 0; end if;
  now_ := greatest(0, least(was + p_change, 2147483647));
  update accounts set balance = now_ where user_id = p_user;
  return now_ - was;
end $$;

-- The settlement log: one row each time settle_all() settles, refunds or
-- corrects a pick (and one for a correction it refused to make), so every
-- balance can be explained afterwards. Rows are only ever added. Players
-- can't read or write it at all; the sync job's secret key can read it.
--   reason          'settled'        first settlement on the result
--                   'swept'          refunded by the safety net (no result came)
--                   'corrected'      settled again on a changed result
--                   'not_corrected'  the result changed but the pick was left
--                                    as it is (a cancelled bout either side)
--   result_*        the result the pick was judged on in this row
--   balance_change  what the player's balance really moved by
--   shortfall       winnings a correction could not take back (balance was
--                   too low); not chased
create table if not exists public.settlement_log (
  id             bigint generated always as identity primary key,
  at             timestamptz not null default now(),
  pick_id        bigint not null,
  user_id        uuid not null references auth.users (id) on delete cascade,
  fight_key      text not null,
  market         text not null,
  selection      text not null,
  stake          integer not null,
  odds           numeric(6,2) not null,
  reason         text not null check (reason in ('settled', 'swept', 'corrected', 'not_corrected')),
  result_winner  text,
  result_method  text,
  result_round   smallint,
  result_finish  boolean,
  old_status     text not null,
  old_payout     bigint not null,
  new_status     text not null,
  new_payout     bigint not null,
  balance_change bigint not null default 0,
  shortfall      bigint not null default 0,
  note           text
);
create index if not exists settlement_log_pick on public.settlement_log (pick_id, at);
create index if not exists settlement_log_fight on public.settlement_log (fight_key, at);
alter table public.settlement_log enable row level security;
revoke all on public.settlement_log from public, anon, authenticated, service_role;
grant select on public.settlement_log to service_role;
create or replace function public.settlement_log_is_append_only()
returns trigger
language plpgsql as $$
begin
  raise exception 'the settlement log is append-only: rows can be added, never changed';
end $$;
drop trigger if exists settlement_log_append_only on public.settlement_log;
create trigger settlement_log_append_only before update on public.settlement_log
  for each row execute function public.settlement_log_is_append_only();

-- settle_all(), in this order:
--  1. A bout the feed re-listed with its corners swapped (flipped_twin)
--     takes the result of its twin, mirrored, so the picks made on the old
--     listing are settled on what really happened. If the twin's result is
--     corrected later, the copy follows it.
--  2. Pending picks on a fight with a result are settled (pick_outcome).
--  3. Corrections: a pick settled on a result that has since changed is
--     settled again on the current one (see below).
--  4. Hot Takes are graded (grade_takes), corrections included.
--  5. The expiry sweep: whatever is still pending on a fight that
--     fight_expired() has given up on is refunded (status 'void', stake
--     back). That covers bouts with no result at all, and method/round/
--     distance picks on a bout whose winner is known but whose finish never
--     was. A sweep refund is final: a result that turns up later never
--     takes it back (the player has had the stake back and may have spent it).
-- Every settlement, refund and correction writes a row to settlement_log.
-- Returns how many picks were settled, refunded or corrected.
--
-- Corrections, exactly:
--   * only picks settled on a result (settled_by 'result'), never a sweep
--     refund, and never anything on a cancelled bout: a bout the scrapers
--     cancelled ('void') that later shows a real result, or a real result
--     that later becomes 'void', leaves the picks as they are and writes a
--     'not_corrected' row (and a notice) once — the scrapers refuse to turn
--     a cancelled bout into a live one, so this is not expected to happen.
--   * only picks settled on the fight the row describes now
--     (settled_on_this_fight): a rematch that was given the same key is a
--     different fight, and its result never touches the first fight's picks.
--   * the fight's result now differs from the one the pick was settled on
--     and changed within 14 days of the start (correction_window). If the
--     correction pays the player out (more than was really added for this
--     pick so far), it also waits until the new result has stood for 12
--     hours (correction_ready). If it takes winnings back, it is made in
--     the first run that sees it: otherwise a player could see it coming
--     on the site and spend the winnings first. A wrong result put right
--     again pays back exactly what was taken, once it has stood 12 hours.
--   * something that was known and is now missing (a method or finish that
--     went back to empty, or the round of a finish) is a hiccup, not a
--     correction: nothing happens, even if the winner changed too. A result
--     that disappears never un-settles anything. (A decision has no round
--     and a draw or No Contest needs nothing else: those are not missing.)
--   * the pick is judged again with pick_outcome(), the same rules as the
--     first time. If that changes its status or payout, the balance moves
--     by the difference between the new payout and what was REALLY added
--     for this pick so far (credited) — never by what should have been —
--     so a result that flips back and forth can't pay twice. The balance
--     stops at 0 (shortfall logged, not chased). settled_at keeps the time
--     of the first settlement; corrected_at says when it was corrected.
--   * the pick then remembers the new result, so the next run does nothing.
--     Each pick is locked while it is handled: two runs at once can't both
--     apply the same correction.
create or replace function public.settle_all()
returns integer
language plpgsql security definer set search_path = public as $$
declare k record; outcome text; pay bigint; moved bigint; n integer := 0;
begin
  -- 1. The old listing's "a" is its twin's "b". Method, round and finish
  -- don't depend on the corner. Only when betting on the old listing closed
  -- no later than the twin's start: then every pick on it was made before
  -- the fight. If the start was moved earlier after the flip that isn't
  -- certain, so the old listing stays without a result and the sweep
  -- refunds it. A listing with a result of its own keeps it; one whose
  -- result was copied (result_from) follows its twin's corrections.
  perform set_config('paf.twin_copy', 'on', true);
  update fights o
     set result_winner = case t.result_winner when 'a' then 'b' when 'b' then 'a' else t.result_winner end,
         result_method = t.result_method, result_round = t.result_round, result_finish = t.result_finish,
         result_from = t.fight_key
    from fights t
   where t.result_winner is not null and flipped_twin(o, t)
     and (o.result_winner is null or o.result_from = t.fight_key)
     and (case t.result_winner when 'a' then 'b' when 'b' then 'a' else t.result_winner end,
          t.result_method, t.result_round, t.result_finish)
         is distinct from (o.result_winner, o.result_method, o.result_round, o.result_finish)
     and coalesce(o.starts_at, o.event_date::timestamp at time zone 'UTC')
         <= coalesce(t.starts_at, t.event_date::timestamp at time zone 'UTC');
  perform set_config('paf.twin_copy', 'off', true);

  -- 2. First settlement.
  for k in
    select p.id, p.user_id, p.fight_key, p.market, p.selection, p.stake, p.odds,
           f.result_winner w, f.result_method m, f.result_round r, f.result_finish fin
    from picks p join fights f using (fight_key)
    where p.status = 'pending' and f.result_winner is not null
    for update of p
  loop
    outcome := pick_outcome(k.market, k.selection, k.w, k.m, k.r, k.fin);
    continue when outcome is null;
    pay := pick_payout(outcome, k.stake, k.odds);
    moved := move_balance(k.user_id, pay);
    update picks set status = outcome, settled_at = now(), payout = pay, settled_by = 'result', credited = moved,
                     judged_winner = k.w, judged_method = k.m, judged_round = k.r, judged_finish = k.fin
     where id = k.id;
    insert into settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,
                                result_winner, result_method, result_round, result_finish,
                                old_status, old_payout, new_status, new_payout, balance_change)
    values (k.id, k.user_id, k.fight_key, k.market, k.selection, k.stake, k.odds, 'settled',
            k.w, k.m, k.r, k.fin, 'pending', 0, outcome, pay, moved);
    n := n + 1;
  end loop;

  -- 3. Corrections.
  for k in
    select p.id, p.user_id, p.fight_key, p.market, p.selection, p.stake, p.odds, p.status, p.payout,
           coalesce(p.credited, p.payout) paid,
           p.judged_winner jw, p.judged_method jm, p.judged_round jr, p.judged_finish jf,
           f.result_winner w, f.result_method m, f.result_round r, f.result_finish fin, f.result_changed_at,
           correction_ready(f) ready
    from picks p join fights f using (fight_key)
    where p.status <> 'pending' and p.settled_by = 'result' and f.result_winner is not null
      and (f.result_winner, f.result_method, f.result_round, f.result_finish)
          is distinct from (p.judged_winner, p.judged_method, p.judged_round, p.judged_finish)
      and correction_window(f)
      and settled_on_this_fight(p, f)
    for update of p
  loop
    if k.w = 'void' or k.jw = 'void' then
      continue when not k.ready;
      if not exists (select 1 from settlement_log l
                     where l.pick_id = k.id and l.reason = 'not_corrected' and l.at >= k.result_changed_at) then
        insert into settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,
                                    result_winner, result_method, result_round, result_finish,
                                    old_status, old_payout, new_status, new_payout, note)
        values (k.id, k.user_id, k.fight_key, k.market, k.selection, k.stake, k.odds, 'not_corrected',
                k.w, k.m, k.r, k.fin, k.status, k.payout, k.status, k.payout,
                format('result was %s, is now %s: a cancelled bout is never settled again', k.jw, k.w));
        raise notice 'Not corrected: % (result was %, is now %) — a cancelled bout is never settled again',
          k.fight_key, k.jw, k.w;
      end if;
      continue;
    end if;
    -- Something known has gone missing (a method or finish that went back
    -- to empty, or the round of a finish): a hiccup, not a correction.
    -- Nothing that a draw or No Contest leaves out counts: it refunds all.
    continue when k.w <> 'draw' and ((k.jm is not null and k.m is null) or (k.jf is not null and k.fin is null)
               or (k.jr is not null and k.r is null and (k.fin is true or k.m in ('KO/TKO', 'Submission'))));
    outcome := pick_outcome(k.market, k.selection, k.w, k.m, k.r, k.fin);
    continue when outcome is null;
    pay := pick_payout(outcome, k.stake, k.odds);
    -- Paying out waits until the new result has stood for 12 hours; taking
    -- back doesn't (see above). Nothing is remembered while it waits.
    continue when pay > k.paid and not k.ready;
    if outcome = k.status and pay = k.payout then
      -- worth the same on the new result: only remember what it was checked on
      update picks set judged_winner = k.w, judged_method = k.m, judged_round = k.r, judged_finish = k.fin
       where id = k.id;
      continue;
    end if;
    moved := move_balance(k.user_id, pay - k.paid);
    update picks set status = outcome, payout = pay, credited = k.paid + moved, corrected_at = now(),
                     judged_winner = k.w, judged_method = k.m, judged_round = k.r, judged_finish = k.fin
     where id = k.id;
    insert into settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,
                                result_winner, result_method, result_round, result_finish,
                                old_status, old_payout, new_status, new_payout, balance_change, shortfall, note)
    values (k.id, k.user_id, k.fight_key, k.market, k.selection, k.stake, k.odds, 'corrected',
            k.w, k.m, k.r, k.fin, k.status, k.payout, outcome, pay, moved,
            greatest(0, k.paid - pay + moved),
            format('result was %s/%s/%s/%s', k.jw, coalesce(k.jm, '-'), coalesce(k.jr::text, '-'),
                   coalesce(k.jf::text, '-')));
    n := n + 1;
  end loop;

  -- 4.
  perform grade_takes();

  -- 5. Expiry sweep. Everything a result could settle was settled above, so a
  -- pick that is still pending here has nothing to settle it.
  for k in
    select p.id, p.user_id, p.fight_key, p.market, p.selection, p.stake, p.odds
    from picks p join fights f using (fight_key)
    where p.status = 'pending' and fight_expired(f, p.created_at)
    for update of p
  loop
    moved := move_balance(k.user_id, k.stake);
    update picks set status = 'void', settled_at = now(), payout = k.stake, settled_by = 'sweep', credited = moved
     where id = k.id;
    insert into settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,
                                old_status, old_payout, new_status, new_payout, balance_change)
    values (k.id, k.user_id, k.fight_key, k.market, k.selection, k.stake, k.odds, 'swept',
            'pending', 0, 'void', k.stake, moved);
    n := n + 1;
  end loop;
  -- Takes on a bout that never got a result have nothing to be graded on.
  update takes t set status = 'void'
  from fights f
  where f.fight_key = t.fight_key and t.status = 'open'
    and f.result_winner is null and fight_expired(f, t.created_at);
  return n;
end $$;

-- ───────────────────────── Leagues ─────────────────────────
-- Private groups with a 6-character invite code. Standings = profit on
-- settled picks (won: payout − stake, lost: −stake), this week (Mon 00:00 UTC)
-- or all time. Only members can see a league's table.
create table if not exists public.leagues (
  id         uuid primary key default gen_random_uuid(),
  name       text not null check (char_length(name) between 3 and 30),
  code       text not null unique check (code ~ '^[A-HJ-NP-Z2-9]{6}$'),
  owner      uuid not null references auth.users (id) on delete cascade,
  created_at timestamptz not null default now()
);
create table if not exists public.league_members (
  league_id uuid not null references public.leagues (id) on delete cascade,
  user_id   uuid not null references auth.users (id) on delete cascade,
  joined_at timestamptz not null default now(),
  primary key (league_id, user_id)
);
alter table public.leagues enable row level security;
alter table public.league_members enable row level security;
revoke all on public.leagues, public.league_members from anon, authenticated;

create or replace function public.create_league(p_name text)
returns table (league_id uuid, code text)
language plpgsql security definer set search_path = public as $$
declare c text; lid uuid; tries int := 0;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  p_name := btrim(p_name);
  if char_length(p_name) not between 3 and 30 then raise exception 'League names are 3-30 characters'; end if;
  if (select count(*) from leagues where owner = auth.uid()) >= 10 then raise exception 'You can run up to 10 leagues'; end if;
  loop  -- no 0/O/1/I so codes are easy to read out loud
    c := (select string_agg(substr('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', 1 + floor(random() * 32)::int, 1), '')
          from generate_series(1, 6));
    exit when not exists (select 1 from leagues where leagues.code = c);
    tries := tries + 1; if tries > 20 then raise exception 'try again'; end if;
  end loop;
  insert into leagues (name, code, owner) values (p_name, c, auth.uid()) returning id into lid;
  insert into league_members (league_id, user_id) values (lid, auth.uid());
  return query select lid, c;
end $$;

create or replace function public.join_league(p_code text)
returns table (league_id uuid, name text)
language plpgsql security definer set search_path = public as $$
declare l leagues;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  select * into l from leagues where leagues.code = upper(btrim(p_code));
  if not found then raise exception 'No league with that code'; end if;
  if (select count(*) from league_members where league_members.league_id = l.id) >= 100 then raise exception 'That league is full'; end if;
  if (select count(*) from league_members where user_id = auth.uid()) >= 20 then raise exception 'You can be in up to 20 leagues'; end if;
  insert into league_members (league_id, user_id) values (l.id, auth.uid()) on conflict do nothing;
  return query select l.id, l.name;
end $$;

create or replace function public.leave_league(p_league uuid)
returns void
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  delete from league_members where league_id = p_league and user_id = auth.uid();
  -- an empty league disappears
  delete from leagues l where l.id = p_league and not exists (select 1 from league_members m where m.league_id = l.id);
end $$;

create or replace function public.my_leagues()
returns table (league_id uuid, name text, code text, members bigint, is_owner boolean)
language sql stable security definer set search_path = public as $$
  select l.id, l.name, l.code, (select count(*) from league_members x where x.league_id = l.id), l.owner = auth.uid()
  from leagues l join league_members m on m.league_id = l.id and m.user_id = auth.uid()
  order by l.created_at;
$$;

create or replace function public.league_table(p_league uuid, p_period text default 'week')
returns table (username text, profit bigint, won bigint, settled bigint)
language plpgsql stable security definer set search_path = public as $$
begin
  if not exists (select 1 from league_members where league_id = p_league and user_id = auth.uid()) then
    raise exception 'Join this league to see its table';
  end if;
  return query
    select coalesce(p.username, 'player'),
           coalesce(sum(case k.status when 'won' then k.payout - k.stake when 'lost' then -k.stake else 0 end), 0)::bigint,
           count(*) filter (where k.status = 'won'),
           count(*) filter (where k.status in ('won', 'lost'))
    from league_members m
    left join profiles p on p.id = m.user_id
    left join picks k on k.user_id = m.user_id and k.status in ('won', 'lost')
         and (p_period = 'all' or k.settled_at >= date_trunc('week', now()))
    where m.league_id = p_league
    group by m.user_id, p.username
    order by 2 desc, 3 desc, 1;
end $$;

-- ───────────────────────── Hot Takes ─────────────────────────
-- One take per player per fight, posted before it starts: back a side and say
-- why in 140 characters. Fans upvote. When the result lands, settle_all()
-- grades it: aged_well / aged_badly (void on a draw). 3 reports hides a take.
create table if not exists public.takes (
  id         bigint generated always as identity primary key,
  user_id    uuid not null references auth.users (id) on delete cascade,
  fight_key  text not null references public.fights (fight_key) on delete cascade,
  side       text not null check (side in ('a', 'b')),
  body       text not null check (char_length(btrim(body)) between 3 and 140),
  status     text not null default 'open' check (status in ('open', 'aged_well', 'aged_badly', 'void')),
  created_at timestamptz not null default now(),
  unique (user_id, fight_key)
);
-- The winner a take was graded on ('a', 'b', 'draw' or 'void'), so a
-- corrected result can grade it again. Empty on open takes and on takes
-- voided because no result ever came.
alter table public.takes add column if not exists graded_winner text;
-- When a take was FIRST graded (a later re-grade doesn't move it), the same
-- way picks keep settled_at: a re-grade only reaches takes graded on the
-- fight the row describes now (see grade_takes).
alter table public.takes add column if not exists graded_at timestamptz;
create table if not exists public.take_votes (
  take_id bigint not null references public.takes (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  primary key (take_id, user_id)
);
create table if not exists public.take_reports (
  take_id bigint not null references public.takes (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  primary key (take_id, user_id)
);
alter table public.takes enable row level security;
alter table public.take_votes enable row level security;
alter table public.take_reports enable row level security;
revoke all on public.takes, public.take_votes, public.take_reports from anon, authenticated;

create or replace function public.post_take(p_fight text, p_side text, p_body text)
returns bigint
language plpgsql security definer set search_path = public as $$
declare f fights; new_id bigint;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  if not exists (select 1 from profiles where id = auth.uid()) then raise exception 'Pick a username first'; end if;
  select * into f from fights where fight_key = p_fight;
  if not found then raise exception 'unknown fight'; end if;
  -- the same rule as picks (fight_closed): a result, a start time that has
  -- passed, or with only a date, that date has begun
  if fight_closed(f) = 'closed' then
    raise exception 'Takes close when the event starts';
  end if;
  if fight_closed(f) = 'off_card' then
    raise exception 'This bout is no longer on the card';
  end if;
  if p_side is null or p_side not in ('a', 'b') then raise exception 'Pick a side'; end if;
  p_body := btrim(regexp_replace(coalesce(p_body, ''), '\s+', ' ', 'g'));
  if char_length(p_body) not between 3 and 140 then raise exception 'Takes are 3-140 characters'; end if;
  if p_body ~* '(https?://|www\.)' then raise exception 'No links in takes'; end if;
  insert into takes (user_id, fight_key, side, body) values (auth.uid(), p_fight, p_side, p_body)
  on conflict (user_id, fight_key) do update set side = excluded.side, body = excluded.body, created_at = now()
  returning id into new_id;
  delete from take_votes where take_id = new_id;  -- an edited take starts over
  return new_id;
end $$;

-- A take can be deleted only while it could still be posted: once the event
-- starts it stays, right or wrong (otherwise a player could delete a take
-- that turned out wrong in the hours before grade_takes() runs, and keep a
-- clean record).
create or replace function public.delete_take(p_take bigint)
returns void
language plpgsql security definer set search_path = public as $$
declare t takes; f fights;
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  select * into t from takes where id = p_take and user_id = auth.uid();
  if not found then raise exception 'Take not found'; end if;
  select * into f from fights where fight_key = t.fight_key;
  if t.status <> 'open' or fight_closed(f) = 'closed' then
    raise exception 'Takes can''t be deleted once the event starts';
  end if;
  delete from takes where id = t.id;
end $$;

create or replace function public.vote_take(p_take bigint, p_up boolean)
returns void
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  if not exists (select 1 from takes where id = p_take) then raise exception 'Take not found'; end if;
  if exists (select 1 from takes where id = p_take and user_id = auth.uid()) then raise exception 'You cannot vote on your own take'; end if;
  if p_up then insert into take_votes values (p_take, auth.uid()) on conflict do nothing;
  else delete from take_votes where take_id = p_take and user_id = auth.uid(); end if;
end $$;

create or replace function public.report_take(p_take bigint)
returns void
language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then raise exception 'sign in first'; end if;
  if not exists (select 1 from takes where id = p_take) then raise exception 'Take not found'; end if;
  if exists (select 1 from takes where id = p_take and user_id = auth.uid()) then raise exception 'You cannot report your own take'; end if;
  insert into take_reports values (p_take, auth.uid()) on conflict do nothing;
end $$;

create or replace function public.fight_takes(p_fights text[])
returns table (id bigint, fight_key text, username text, side text, body text, status text,
               votes bigint, voted boolean, mine boolean, created_at timestamptz)
language sql stable security definer set search_path = public as $$
  select t.id, t.fight_key, p.username, t.side, t.body, t.status,
         (select count(*) from take_votes v where v.take_id = t.id),
         exists (select 1 from take_votes v where v.take_id = t.id and v.user_id = auth.uid()),
         t.user_id = auth.uid(),
         t.created_at
  from takes t join profiles p on p.id = t.user_id
  where t.fight_key = any (p_fights[1:100])
    and (select count(*) from take_reports r where r.take_id = t.id) < 3
  order by 7 desc, t.created_at desc
  limit 500;
$$;

-- aged_well / aged_badly / void for a take backing `side` on result `w`.
create or replace function public.take_grade(p_side text, w text)
returns text
language sql immutable as $$
  select case when w in ('draw', 'void') then 'void' when p_side = w then 'aged_well' else 'aged_badly' end;
$$;

-- Grades open takes on their fight's result, and grades again a take whose
-- fight's winner was corrected — once the change has stood for 12 hours and
-- if it came within 14 days of the start (correction_ready); a cancelled
-- bout ('void') on either side changes nothing. Takes carry no Chang, so
-- there is nothing to take back and nothing gained by waiting either way.
-- Like picks (settled_on_this_fight), only a take graded on the fight the
-- row describes now is graded again: a rematch that was given the same key
-- (the row's start moved to a later card) is a different fight.
create or replace function public.grade_takes()
returns integer
language plpgsql security definer set search_path = public as $$
declare first_time integer; again integer;
begin
  update takes t set status = take_grade(t.side, f.result_winner), graded_winner = f.result_winner,
                     graded_at = now()
  from fights f
  where f.fight_key = t.fight_key and t.status = 'open' and f.result_winner is not null;
  get diagnostics first_time = row_count;
  update takes t set status = take_grade(t.side, f.result_winner), graded_winner = f.result_winner
  from fights f
  where f.fight_key = t.fight_key and t.status <> 'open' and t.graded_winner is not null
    and f.result_winner is not null and f.result_winner is distinct from t.graded_winner
    and 'void' not in (f.result_winner, t.graded_winner)
    and correction_ready(f)
    and coalesce(t.graded_at >= coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC') - interval '1 day',
                 false);
  get diagnostics again = row_count;
  return first_time + again;
end $$;

-- ───────────────────────── upgrading to corrections ─────────────────────────
-- Does a settled pick disagree with its fight's result as it is now? Used
-- once, for picks settled before this version: the version before settled a
-- pick once and never again, so a result corrected before this version was
-- pasted (ONE Friday Fights 180, Caliskan v Onodera) left its picks settled
-- the wrong way. Only a disagreement that is certain counts: the result is
-- a real one (not a cancelled bout), and for a method, round or distance
-- pick it says everything those need (a result that is missing something
-- may just be a hiccup in the source).
create or replace function public.settled_on_another_result(p public.picks, f public.fights)
returns boolean
language sql stable set search_path = public as $$
  select coalesce(
    p.status in ('won', 'lost', 'void') and f.result_winner is not null and f.result_winner <> 'void'
    and settled_on_this_fight(p, f)
    and (p.market = 'winner' or f.result_winner = 'draw' or f.result_method = 'Draw'
         or (f.result_method is not null and f.result_finish is not null
             and (f.result_round is not null or f.result_finish is false)))
    and pick_outcome(p.market, p.selection, f.result_winner, f.result_method, f.result_round, f.result_finish) is not null
    and (pick_outcome(p.market, p.selection, f.result_winner, f.result_method, f.result_round, f.result_finish),
         pick_payout(pick_outcome(p.market, p.selection, f.result_winner, f.result_method, f.result_round, f.result_finish),
                     p.stake, p.odds))
        is distinct from (p.status, p.payout::bigint),
    false);
$$;

-- Picks and takes settled before this version don't say what they were
-- settled on. Filled in once (only rows still empty are touched, so pasting
-- this file again changes nothing):
--   * judged_* = the fight's result as it is now, so only a change from now
--     on is a correction — when the pick agrees with that result. A pick
--     that was settled on a result that has since changed
--     (settled_on_another_result) keeps judged_* empty: this file does not
--     settle it again by itself (that is money moving that nobody looked
--     at), and the list at the very end of this file shows it. SETUP.md,
--     "Picks settled before a correction", says what to do with that list.
--   * settled_by: every won or lost pick was settled on the result. A
--     refund ('void') counts as one only when that is certain — the result
--     as it is now refunds the pick (a draw, a No Contest, a cancelled bout,
--     a finish of unknown type), it was refunded within 10 days of the start
--     (the safety net's own 10-day rule can't have done it), and the bout
--     had not been missing for 3 days when it was refunded (nor its 3-day
--     rule). Any other refund counts as a sweep refund: final.
--   * credited = payout (what settlement added to the balance).
with earlier as (
  select p.id from picks p join fights f using (fight_key)
   where p.status <> 'pending' and p.settled_by is null and settled_on_another_result(p, f))
update picks p
   set settled_by = case
         when p.status in ('won', 'lost') then 'result'
         when pick_outcome(p.market, p.selection, f.result_winner, f.result_method, f.result_round, f.result_finish) = 'void'
              and p.settled_at < coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC') + interval '10 days'
              and (f.last_seen_at is null or f.last_seen_at >= p.settled_at - interval '3 days') then 'result'
         else 'sweep' end,
       judged_winner = case when p.id in (select id from earlier) then null else f.result_winner end,
       judged_method = case when p.id in (select id from earlier) then null else f.result_method end,
       judged_round  = case when p.id in (select id from earlier) then null else f.result_round end,
       judged_finish = case when p.id in (select id from earlier) then null else f.result_finish end,
       credited = coalesce(p.credited, p.payout)
  from fights f
 where f.fight_key = p.fight_key and p.status <> 'pending' and p.settled_by is null;
-- Takes the same way: a take graded on a winner that has since changed keeps
-- graded_winner empty (the one-off in SETUP.md grades it again).
update takes t set graded_winner = f.result_winner
  from fights f
 where f.fight_key = t.fight_key and t.graded_winner is null and f.result_winner is not null
   and ((t.status in ('aged_well', 'aged_badly') and take_grade(t.side, f.result_winner) = t.status)
        or (t.status = 'void' and f.result_winner in ('draw', 'void')));
-- Takes graded before graded_at existed: graded "now" (when this file is
-- pasted). Their fights have all started, so a later correction still
-- grades them again; a rematch that moves the row's start past today
-- does not.
update takes set graded_at = now()
 where graded_at is null and graded_winner is not null and status <> 'open';
-- A listing that got its result from its flipped twin before this version:
-- the copy follows the twin from now on. Only where the two agree now.
update fights o set result_from = t.fight_key
  from fights t
 where o.result_from is null and o.result_winner is not null and flipped_twin(o, t)
   and (o.last_seen_at is null or o.last_seen_at < t.last_seen_at)
   and (case t.result_winner when 'a' then 'b' when 'b' then 'a' else t.result_winner end,
        t.result_method, t.result_round, t.result_finish)
       is not distinct from (o.result_winner, o.result_method, o.result_round, o.result_finish);

-- ───────────────────────── who can call what ─────────────────────────
revoke all on function public.my_account(), public.set_username(text),
  public.place_pick(text, text, text, integer), public.claim_topup(), public.leaderboard(integer),
  public.submit_score(text, int, text), public.score_summary(text[]), public.fan_verdicts(text[]),
  public.settle_all(), public.market_odds(public.fights, text, text)
  from public, anon, authenticated;
grant execute on function public.leaderboard(integer), public.score_summary(text[]), public.fan_verdicts(text[])
  to anon, authenticated;
revoke all on function public.password_login_name(), public.username_available(text) from public, anon, authenticated;
grant execute on function public.username_available(text) to anon, authenticated;
grant execute on function public.password_login_name() to authenticated;
grant execute on function public.my_account(), public.set_username(text),
  public.place_pick(text, text, text, integer), public.claim_topup(),
  public.submit_score(text, int, text)
  to authenticated;
revoke all on function public.create_league(text), public.join_league(text), public.leave_league(uuid),
  public.my_leagues(), public.league_table(uuid, text), public.post_take(text, text, text),
  public.delete_take(bigint), public.vote_take(bigint, boolean), public.report_take(bigint),
  public.fight_takes(text[]), public.grade_takes(), public.fight_expired(public.fights, timestamptz),
  public.flipped_twin(public.fights, public.fights)
  from public, anon, authenticated;
revoke all on function public.fights_stamp(), public.correction_ready(public.fights),
  public.correction_window(public.fights),
  public.pick_outcome(text, text, text, text, smallint, boolean), public.pick_payout(text, integer, numeric),
  public.move_balance(uuid, bigint), public.settlement_log_is_append_only(), public.take_grade(text, text),
  public.settled_on_another_result(public.picks, public.fights),
  public.fight_closed(public.fights), public.fan_score_counts(public.fights, integer),
  public.settled_on_this_fight(public.picks, public.fights)
  from public, anon, authenticated;
grant execute on function public.fight_takes(text[]) to anon, authenticated;
grant execute on function public.create_league(text), public.join_league(text), public.leave_league(uuid),
  public.my_leagues(), public.league_table(uuid, text), public.post_take(text, text, text),
  public.delete_take(bigint), public.vote_take(bigint, boolean), public.report_take(bigint)
  to authenticated;
-- settle_all() and writes to fights: service role only (the GitHub sync job).
grant execute on function public.settle_all() to service_role;
grant all on public.fights to service_role;

-- A new column is invisible to the API until it re-reads the table layout.
-- Supabase normally does that by itself after a change; this makes sure, so
-- the sync job's next run sees the new columns.
notify pgrst, 'reload schema';

-- ───────────────────────── what the SQL editor shows ─────────────────────────
-- Picks settled before this version on a result that was corrected before
-- this version was pasted: settled the wrong way, and nothing settles them
-- again by itself. Usually this list is EMPTY ("Success. No rows returned"):
-- then there is nothing to do. If it lists picks, SETUP.md, "Picks settled
-- before a correction", says what to do. Pasting this file again shows the
-- list again, until they are dealt with.
select f.event_name, f.fighter_a, f.fighter_b, p.fight_key,
       f.result_winner as result_now, p.market, p.selection, p.stake, p.status as settled_as, p.payout,
       pick_outcome(p.market, p.selection, f.result_winner, f.result_method, f.result_round, f.result_finish)
         as should_be,
       p.id as pick_id
  from public.picks p join public.fights f using (fight_key)
 where p.settled_by = 'result' and p.judged_winner is null and settled_on_another_result(p, f)
 order by f.starts_at, p.fight_key, p.id;
