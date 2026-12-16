-- Pick A Fight — one-off: settle again the picks that were settled on a
-- result which was corrected BEFORE the "settle again when a result is
-- corrected" version of supabase/setup.sql was pasted
-- Paste this whole file into Supabase → SQL Editor → Run.
--
-- ┌─ Run this only AFTER pasting the current supabase/setup.sql ────────────┐
-- │ and only if the list at the end of that paste was NOT empty. Look at   │
-- │ that list first: every line on it is a pick this file will change.     │
-- └─────────────────────────────────────────────────────────────────────────┘
--
-- What went wrong
--   Until this version a pick was settled once, on the first result, and
--   never again. A result the source put right afterwards left the picks
--   settled the wrong way. The known case: ONE Friday Fights 180, Caliskan v
--   Onodera (fight f2jpxib), first written as a win for Onodera and put
--   right as a win for Caliskan on 2026-11-30. The Onodera picks were paid,
--   the Caliskan picks lost. supabase/setup.sql settles a corrected result
--   again from now on, but only within 14 days of the fight and only for a
--   change it sees itself — so it lists these picks and leaves them alone.
--
-- What this does (all in one transaction: everything happens, or nothing)
--   For each pick on that list, exactly what settle_all() does with a
--   correction:
--   * the pick becomes what it is worth on the result as it is now (won,
--     lost, or refunded on a draw / No Contest);
--   * the balance moves by the difference between the new payout and what
--     was really added for the pick. A player who should have won is paid.
--     A player who was paid by mistake has the winnings taken back — only as
--     far as the balance goes, never below 0; the rest is written down as
--     "shortfall" and not chased;
--   * a row is written to settlement_log (reason 'corrected', note "one-off:
--     settled before corrections existed"), so the balance can be explained;
--   * the pick remembers the result it was settled on, so it drops off the
--     list and settle_all() won't touch it again for this result.
--   Hot Takes graded on the old winner are graded again too (aged well <->
--   aged badly); they carry no Chang.
--   The 14-day limit does not apply here: this is a decision you take once,
--   having seen the list.
--
-- Safe to run twice: the second run finds nothing left to do.
--
-- What you see afterwards: one line per pick this file has changed, with
-- what it moved on the balance (a second run shows the same lines again and
-- changes nothing). Paste supabase/setup.sql again if you like: its list at
-- the end should now be empty.

begin;

do $$
begin
  if not exists (select 1 from information_schema.columns
                 where table_schema = 'public' and table_name = 'picks' and column_name = 'judged_winner') then
    raise exception 'Paste the current supabase/setup.sql first (this file needs what it adds). Nothing was changed.';
  end if;
end $$;

do $$
declare k record; outcome text; pay bigint; moved bigint;
begin
  for k in
    select p.id, p.user_id, p.fight_key, p.market, p.selection, p.stake, p.odds, p.status, p.payout,
           coalesce(p.credited, p.payout) paid,
           f.result_winner w, f.result_method m, f.result_round r, f.result_finish fin
    from public.picks p join public.fights f using (fight_key)
    where p.settled_by = 'result' and p.judged_winner is null and public.settled_on_another_result(p, f)
    order by p.id
    for update of p
  loop
    outcome := public.pick_outcome(k.market, k.selection, k.w, k.m, k.r, k.fin);
    pay := public.pick_payout(outcome, k.stake, k.odds);
    moved := public.move_balance(k.user_id, pay - k.paid);
    update public.picks
       set status = outcome, payout = pay, credited = k.paid + moved, corrected_at = now(),
           judged_winner = k.w, judged_method = k.m, judged_round = k.r, judged_finish = k.fin
     where id = k.id;
    insert into public.settlement_log (pick_id, user_id, fight_key, market, selection, stake, odds, reason,
                                       result_winner, result_method, result_round, result_finish,
                                       old_status, old_payout, new_status, new_payout, balance_change, shortfall, note)
    values (k.id, k.user_id, k.fight_key, k.market, k.selection, k.stake, k.odds, 'corrected',
            k.w, k.m, k.r, k.fin, k.status, k.payout, outcome, pay, moved,
            greatest(0, k.paid - pay + moved),
            'one-off: settled before corrections existed');
  end loop;
end $$;

-- Hot Takes graded on the old winner are graded again (they carry no Chang).
update public.takes t set status = public.take_grade(t.side, f.result_winner), graded_winner = f.result_winner
  from public.fights f
 where f.fight_key = t.fight_key and t.graded_winner is null and t.status in ('aged_well', 'aged_badly')
   and f.result_winner is not null and f.result_winner <> 'void'
   and public.take_grade(t.side, f.result_winner) <> t.status;

commit;

select l.at, l.fight_key, f.event_name, f.fighter_a, f.fighter_b, l.result_winner as result_now,
       l.market, l.selection, l.stake, l.old_status, l.old_payout, l.new_status, l.new_payout,
       l.balance_change, l.shortfall, l.pick_id
  from public.settlement_log l
  join public.fights f using (fight_key)
 where l.note = 'one-off: settled before corrections existed'
 order by l.id;
