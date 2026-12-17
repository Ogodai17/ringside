-- Pick A Fight — one-off, step 2 of 2: MOVE picks from renamed / flipped bouts
-- onto the fight that got the real result
-- Paste this whole file into Supabase → SQL Editor → Run.
--
-- ┌─ RUN THIS BEFORE the new settle_all() runs for the first time ──────────┐
-- │ i.e. BEFORE you paste the new supabase/setup.sql. If you already did,   │
-- │ run this right now: the next sync calls settle_all(), and syncs run at  │
-- │ least once a day and on every push to main, so "later today" can be     │
-- │ too late. The new settle_all() refunds every pick that has waited 10    │
-- │ days past its fight. Once a pick is refunded this file leaves it alone  │
-- │ (the "already_settled" column shows how many), and its player keeps the │
-- │ refund instead of the result.                                           │
-- └─────────────────────────────────────────────────────────────────────────┘
-- It works with the old and the new setup.sql alike.
--
-- What went wrong
--   A pick is tied to its fight by fight_key, made from "promotion | event
--   name | fighter A | fighter B". For the bouts listed below the scraper
--   later respelled a name or listed the same two fighters the other way
--   round. That made a new key; the result was stored under the new key, and
--   picks made under the old key have been pending ever since.
--   (This can't happen to new bouts any more: each fight now keeps the key
--   it was first given, saved with it in the data files — see
--   scraper/fight_identity.py. So this list is complete and stays as it is.)
--
-- What this does (all in one transaction: everything happens, or nothing)
--   * Pending picks on an old key move to the surviving key. Where the two
--     fighters swapped places, a winner pick on "a" becomes "b" and the other
--     way round, so it still backs the same fighter. Method / round /
--     distance picks don't depend on the order and move as they are. Stake
--     and the odds the player took are not changed.
--   * Open Hot Takes move the same way (side swapped where the bout flipped).
--     A player can have only one take per fight: if they already have one on
--     the surviving fight that one stays, and if they have takes on several
--     old spellings the newest one moves. The others are closed as 'void'.
--   * People's Scorecard cards move the same way (a/b swapped where the bout
--     flipped); a card the player already has on the surviving fight wins.
--   * Nothing is paid out here. Balances change when you run settle_all().
--   * A pair whose surviving fight isn't in the database is skipped, and the
--     result table says so.
--   Supabase may warn that the query deletes data and ask you to confirm.
--   That is the scorecard tidy-up in step 3 (cards are copied to the surviving
--   fight first) and two temporary helper tables; nothing else is deleted.
--
-- Safe to run twice: the second run finds nothing left on the old keys and
-- changes nothing. The picks it moved are on the surviving keys by then,
-- which are never themselves moved (the file checks that before it starts).
--
-- What this does NOT touch — the new settle_all() refunds all of these
--   Bouts that were removed, had an opponent replaced, or moved to another
--   event are different fights, not renames. Their picks are refunded by the
--   expiry sweep in the new supabase/setup.sql.
--
-- How each pair was checked
--   Replayed every committed version of data/events.json (88, the first from
--   2026-09-17) and data/ufc_events.json (74, the first from 2026-10-26) up to
--   commit 2566019 of 2026-12-14 01:28 UTC, with tests/history_replay.py on
--   the repository's WHOLE history (a shallow clone shows only its newest
--   commits; the first version of this list was made from one and missed the
--   three bouts of 2026-11-05 below).
--   The database went live with commit 737ea2a on 2026-11-05 05:45 UTC, so
--   only bouts that were listed at or after that moment can hold picks.
--   ONE pairs: both fighters' onefc.com profile links are the same in the old
--   and the new listing (two exceptions, explained at their rows).
--   UFC pairs (ESPN gives no profile links): the same two full names on the
--   same card, with records that follow on from one listing to the next.
--   Keys are scraper/sync_db.py fight_key() of the names shown;
--   tests/unit/test_oneoff_remap.py checks every one of them, and checks the
--   list against the history again.
--
-- Looked at and NOT included
--   * ONE Friday Fights 181 — "Kumanthong Jitmuangnon v Berkbarn
--     Lookmuangpet" (fif3fjj) became "No ContestNC v No ContestNC" (f7uci5k):
--     same two fighters, but the bout was a No Contest and the new listing
--     has no result to settle on. A No Contest is a refund, which is what
--     the expiry sweep gives the picks on both keys.
--   * "Songchainoi Kiatsongrit v Rifdean Masdor" (fr4yb7y) moved from ONE
--     Friday Fights 181 to 182, and "Sangarthit Looksaikongdin v Zhao
--     Chongyang" (fjpptj9) from 182 to 183: moved to another event, so
--     refunded, not remapped.
--   * Opponent replaced or bout removed (refunded): UFC 334 "Adrian Yañez v
--     Juan Diaz", UFC Fight Night "Israel Adesanya v Shara Magomedov", UFC 335
--     "Damian Pinas v Baisangur Susurkaev", and every other line of the
--     history replay that has no "same fighters now listed as" entry.
--   * Renamed, but only ever listed before the database was live, so no pick
--     can be on the old key: UFC Fight Night "Jonny Parsons v Jose Henrique"
--     (fxisfw0, last listed 2026-11-02; later "Jonny Parsons v José Souza"),
--     and two ONE Friday Fights 176 bouts whose first fighter was misread as
--     "WINTKO (R1)TKO (R1)" / "WINTKO (R2)TKO (R2)" (ffeckws, f2u1afh, last
--     listed 2026-10-30).

begin;

-- The list: old key → surviving key. flipped = the two fighters swapped places.
create temp table paf_remap (
  old_key text primary key,
  new_key text not null,
  flipped boolean not null,
  bout    text not null
) on commit drop;

insert into paf_remap (old_key, new_key, flipped, bout) values
  -- ONE Friday Fights 177 & The Inner Circle 37 (2026-11-06)
  --   both listed under the old spelling until the evening of 2026-11-05,
  --   the first day accounts were open
  --   fandd6t  Chatpet Suablackmuaythai v Saipetlek Rongsamak Orborjor Udon Thani
  --   survivor fd0mjvp  Chatpet NP Suablackmuaythai v Saipetlek Rongsamak Orborjor Udon Thani
  --   (profile links chatpet-suablackmuaythai +
  --   saipetlek-rongsamak-orborjor-udon-thani in both)
  ('fandd6t', 'fd0mjvp', false, 'ONE FF177: Chatpet Suablackmuaythai v Saipetlek Rongsamak Orborjor Udon Thani → Chatpet NP Suablackmuaythai v …'),
  --   ffflvwx  Marats Jankovskis v Retsu Sashida
  --   survivor fmxphul  Marat Jankovskij v Retsu Sashida
  --   (Sashida's profile link is the same. Jankovskij's link was corrected
  --   with his name, marats-jankovskis → marat-jankovskij; same bout number,
  --   weight class, country (Latvia) and odds in the listing before and the
  --   listing after.)
  ('ffflvwx', 'fmxphul', false, 'ONE FF177: Marats Jankovskis v Retsu Sashida → Marat Jankovskij v Retsu Sashida'),
  -- ONE Friday Fights 181 & The Inner Circle 41 (2026-12-04)
  --   three old spellings of one bout, all listed Panpayak first:
  --     fgw2tid  Panpayak Jitmuangnon v Lamnamoonlek Torfunfarm
  --     fjwhwhy  Panpayak Jitmuangnon v Lamnamoonlek TDet99
  --     fjwhkmu  Panpayak Jitmuangnon v Lamnamoonlek TDed99
  --   survivor fqc937o  Lamnamoonlek TDed99 v Panpayak Jitmuangnon
  --   (profile links panpayak + lamnamoonlek-tded99 in all four)
  ('fgw2tid', 'fqc937o', true,  'ONE FF181: Panpayak Jitmuangnon v Lamnamoonlek Torfunfarm → Lamnamoonlek TDed99 v Panpayak Jitmuangnon'),
  ('fjwhwhy', 'fqc937o', true,  'ONE FF181: Panpayak Jitmuangnon v Lamnamoonlek TDet99 → Lamnamoonlek TDed99 v Panpayak Jitmuangnon'),
  ('fjwhkmu', 'fqc937o', true,  'ONE FF181: Panpayak Jitmuangnon v Lamnamoonlek TDed99 → Lamnamoonlek TDed99 v Panpayak Jitmuangnon'),
  --   fr3mdwb  Gingsanglek Wor Kumchamnarn v Petmuangsri TDet99
  --   survivor fr3m217  Gingsanglek Wor Kumchamnarn v Petmuangsri TDed99
  --   (profile links gingsanglek-tor-laksong + petmuangsri in both)
  ('fr3mdwb', 'fr3m217', false, 'ONE FF181: Gingsanglek Wor Kumchamnarn v Petmuangsri TDet99 → … v Petmuangsri TDed99'),
  -- ONE Friday Fights 182 & The Inner Circle 42 (2026-12-11)
  --   fteeqml  Rasul Rahimov v Moses Mokharidx   (listed like this for one day)
  --   survivor fnp1kav  Rasul Rahimov v Moses Mokhari
  --   (Rahimov's profile link is the same. Mokhari's link was corrected with
  --   his name, moses-mokharidx → moses-mokhari; same bout number, weight
  --   class, country and odds before and after, and no "Mokharidx" on the
  --   saved event page.)
  ('fteeqml', 'fnp1kav', false, 'ONE FF182: Rasul Rahimov v Moses Mokharidx → Rasul Rahimov v Moses Mokhari'),
  -- ONE Friday Fights 178 & The Inner Circle 38 (2026-11-13)
  --   fy4f5xu  Nattakorn Kesorn v Mathew Gesto
  --   survivor f7w3sk8  Natakorn Kesorn v Mathew Gesto
  --   (profile links nattakorn-kesorn + mathew-gesto in both)
  ('fy4f5xu', 'f7w3sk8', false, 'ONE FF178: Nattakorn Kesorn v Mathew Gesto → Natakorn Kesorn v Mathew Gesto'),
  -- UFC 335 (2026-12-12)
  --   fqvivvk  Sergei Pavlovich v Alex Pereira
  --   survivor fklpqh2  Alex Pereira v Sergei Pavlovich
  ('fqvivvk', 'fklpqh2', true,  'UFC 335: Sergei Pavlovich v Alex Pereira → Alex Pereira v Sergei Pavlovich'),
  -- UFC 334 (2026-11-14)
  --   fx70jdr  Juan Diaz v Alatengheili
  --   survivor fr09ci5  Alatengheili v Juan Diaz
  ('fx70jdr', 'fr09ci5', true,  'UFC 334: Juan Diaz v Alatengheili → Alatengheili v Juan Diaz'),
  -- UFC Fight Night (2026-11-21)
  --   fq03oqp  Asu Almabayev v Kyoji Horiguchi   (until 2026-11-05, the first
  --            day accounts were open; records 24-3-0 / 36-6-0)
  --   survivor fjozjz   Kyoji Horiguchi v Asu Almabayev   (same records, swapped)
  ('fq03oqp', 'fjozjz', true,   'UFC Fight Night 2026-11-21: Asu Almabayev v Kyoji Horiguchi → Kyoji Horiguchi v Asu Almabayev');

-- A surviving key must never also be an old key: that is what makes a second
-- run harmless (nothing it moved can be moved, or flipped, again).
do $$
begin
  if exists (select 1 from paf_remap a join paf_remap b on a.new_key = b.old_key) then
    raise exception 'remap list is wrong: a surviving key is also listed as an old key';
  end if;
end $$;

-- The result table shown at the end. Filled in with "before" numbers here.
drop table if exists pg_temp.paf_remap_report;
create temp table paf_remap_report as
select m.bout, m.old_key, m.new_key, m.flipped,
       case when n.fight_key is null then 'NOT IN DATABASE - pair skipped'
            else coalesce(n.result_winner, 'no result yet') end                as result_on_new_key,
       (select count(*) from public.picks p
         where p.fight_key = m.old_key and p.status = 'pending')              as pending_before,
       0::bigint as picks_moved,
       0::bigint as stake_moved,
       0::bigint as pending_left,
       (select count(*) from public.picks p
         where p.fight_key = m.old_key and p.status <> 'pending')             as already_settled,
       0::bigint as takes_moved,
       0::bigint as takes_closed,
       (select count(*) from public.fan_scores s
         where s.fight_key = m.old_key and n.fight_key is not null)           as scorecards
from paf_remap m
left join public.fights n on n.fight_key = m.new_key;

-- 1. Picks. Only pending ones, and only when the surviving fight exists.
with moved as (
  update public.picks p
     set fight_key = m.new_key,
         selection = case when m.flipped and p.market = 'winner'
                          then case p.selection when 'a' then 'b' when 'b' then 'a' else p.selection end
                          else p.selection end
    from paf_remap m
   where p.fight_key = m.old_key
     and p.status = 'pending'
     and exists (select 1 from public.fights n where n.fight_key = m.new_key)
  returning m.old_key, p.stake
)
update paf_remap_report r
   set picks_moved = t.n, stake_moved = t.stake
  from (select old_key, count(*) as n, sum(stake) as stake from moved group by old_key) t
 where t.old_key = r.old_key;

-- 2. Hot Takes. One take per player per fight, so per player and surviving
--    fight only the newest open take moves, and only if the player has no
--    take there already.
with ranked as (
  select t.id, m.old_key, m.new_key, m.flipped,
         row_number() over (partition by t.user_id, m.new_key
                            order by t.created_at desc, t.id desc) as newest_first
    from public.takes t
    join paf_remap m on m.old_key = t.fight_key
   where t.status = 'open'
     and exists (select 1 from public.fights n where n.fight_key = m.new_key)
     and not exists (select 1 from public.takes x
                      where x.user_id = t.user_id and x.fight_key = m.new_key)
), moved as (
  update public.takes t
     set fight_key = r.new_key,
         side = case when r.flipped then case t.side when 'a' then 'b' else 'a' end else t.side end
    from ranked r
   where r.id = t.id and r.newest_first = 1
  returning r.old_key
)
update paf_remap_report r
   set takes_moved = t.n
  from (select old_key, count(*) as n from moved group by old_key) t
 where t.old_key = r.old_key;

--    Open takes still on an old key are the duplicates: close them ungraded.
with closed as (
  update public.takes t
     set status = 'void'
    from paf_remap m
   where t.fight_key = m.old_key
     and t.status = 'open'
     and exists (select 1 from public.fights n where n.fight_key = m.new_key)
  returning m.old_key
)
update paf_remap_report r
   set takes_closed = t.n
  from (select old_key, count(*) as n from closed group by old_key) t
 where t.old_key = r.old_key;

-- 3. People's Scorecard. Round cards are a108 a109 even b109 b108 and verdicts
--    a1 a2 a3 b1 b2 b3 draw: swapping the first letter a<->b swaps the fighter.
--    A player with cards on several old spellings keeps the newest per round.
insert into public.fan_scores (fight_key, round, user_id, pick, updated_at)
select distinct on (m.new_key, s.round, s.user_id)
       m.new_key, s.round, s.user_id,
       case when m.flipped and s.pick like 'a%' then 'b' || substr(s.pick, 2)
            when m.flipped and s.pick like 'b%' then 'a' || substr(s.pick, 2)
            else s.pick end,
       s.updated_at
  from public.fan_scores s
  join paf_remap m on m.old_key = s.fight_key
 where exists (select 1 from public.fights n where n.fight_key = m.new_key)
 order by m.new_key, s.round, s.user_id, s.updated_at desc, m.old_key
  on conflict (fight_key, round, user_id) do nothing;

--    The old cards are now copied (or beaten by a card the player already had
--    on the surviving fight). Nothing on the site can show them any more.
delete from public.fan_scores s
 using paf_remap m
 where s.fight_key = m.old_key
   and exists (select 1 from public.fights n where n.fight_key = m.new_key);

-- "After" number: pending picks still on the old key (0 unless the pair was skipped).
update paf_remap_report r
   set pending_left = (select count(*) from public.picks p
                        where p.fight_key = r.old_key and p.status = 'pending');

commit;

-- The result. One line per pair: pending_before = picks_moved + pending_left.
-- All zeros on a line means there was nothing to move (or it was moved earlier).
-- scorecards = People's Scorecard cards that were on the old key.
--
-- NEXT STEP — this file moved picks, it did not pay anyone. Now run:
--
--     select settle_all();
--
-- (new query, paste that one line, Run). It settles the moved picks on the
-- real results and returns how many picks it settled.
select bout, old_key, new_key, flipped, result_on_new_key,
       pending_before, picks_moved, stake_moved, pending_left, already_settled,
       takes_moved, takes_closed, scorecards,
       'now run:  select settle_all();' as next_step
from paf_remap_report
order by bout;
