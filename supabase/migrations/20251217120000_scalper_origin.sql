-- Paper scalp trades share paper_trades. Still no live orders.

alter table public.paper_trades
  drop constraint if exists paper_trades_origin_check;

alter table public.paper_trades
  add constraint paper_trades_origin_check
  check (origin in ('paper', 'backtest', 'server', 'scalper'));
