-- Pick A Fight — one-off, step 1 of 2: COUNT picks that are stuck
-- Paste into Supabase → SQL Editor → Run.
--
-- READ-ONLY. This is one SELECT: it changes nothing and is safe to run as
-- often as you like, before and after the repair.
--
-- What it shows
--   Every fight that started more than 3 days ago and still has picks that
--   were never paid out or refunded ("pending"), one line per fight:
--     pending_picks  how many picks are stuck on it
--     total_stake    how much Chang those players are still waiting for
--     result_winner  empty = the fight never got a result under this key;
--                    a/b = it has a winner, and the stuck picks are
--                    method/round/distance picks whose finish was never known
--
-- Why picks get stuck
--   A pick is tied to its fight by fight_key. Until December 2026 the key
--   was worked out again on every run from the promotion, the event name and
--   the two fighters' names in A-then-B order. When the scraper respelled a
--   name, listed the two fighters the other way round, swapped an opponent
--   or dropped the bout, the result arrived under a different key (or
--   never), and picks on the old key waited forever.
--   Since then each fight keeps the key it was first given (it is saved with
--   the fight in the data files), so a respelled name or swapped corners no
--   longer move a fight to another key. A replaced opponent still makes a
--   new fight with a new key, and a dropped bout still gets no result: the
--   picks on those are refunded by settle_all()'s expiry sweep.
--
-- What to do with the list
--   1. Run 2026-12-02-remap-renamed-bouts.sql. It moves the picks on bouts
--      that were only renamed or flipped onto the fight that got the result,
--      so they are settled on what really happened.
--   2. Paste the current supabase/setup.sql (safe to re-run) and run
--        select settle_all();
--      Its expiry sweep refunds everything else on this list.
--   Run this file again afterwards: it should come back empty, apart from
--   fights that started less than 10 days ago and aren't being refunded yet.

select f.fight_key,
       f.promotion,
       f.event_name,
       f.fighter_a,
       f.fighter_b,
       f.starts_at,
       count(*)                  as pending_picks,
       sum(p.stake)              as total_stake,
       count(distinct p.user_id) as players,
       f.result_winner
from public.picks p
join public.fights f using (fight_key)
where p.status = 'pending'
  and coalesce(f.starts_at, f.event_date::timestamp at time zone 'UTC') < now() - interval '3 days'
group by f.fight_key
order by f.starts_at, f.event_name, f.fighter_a;
