-- Historical training results and the server-side paper runner.
-- Still paper only. No live orders.
-- RLS stays forced. The API uses the service role.

alter table public.paper_trades
  add column if not exists origin text not null default 'paper';

alter table public.paper_trades
  drop constraint if exists paper_trades_origin_check;
alter table public.paper_trades
  add constraint paper_trades_origin_check
  check (origin in ('paper', 'backtest', 'server'));

create index if not exists paper_trades_origin_idx
  on public.paper_trades (origin, closed_at desc);

create table if not exists public.training_runs (
  id text primary key
    check (id ~ '^[a-z0-9_-]{8,80}$'),
  summary jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists public.server_decisions (
  bot_id text not null check (bot_id ~ '^[A-Za-z0-9_.:-]{1,80}$'),
  candle_open bigint not null,
  symbol text not null,
  decision text not null,
  sentence text not null,
  created_at timestamptz not null default now(),
  primary key (bot_id, candle_open)
);

alter table public.training_runs enable row level security;
alter table public.training_runs force row level security;
alter table public.server_decisions enable row level security;
alter table public.server_decisions force row level security;

revoke all on table public.training_runs from anon, authenticated;
revoke all on table public.server_decisions from anon, authenticated;

insert into public.paper_profiles (client_id, balance, initial_balance)
values ('server-paper', 10000, 10000)
on conflict (client_id) do nothing;

insert into public.paper_profiles (client_id, balance, initial_balance)
values ('train-backtest', 10000, 10000)
on conflict (client_id) do nothing;

insert into public.agents (client_id, bot_id, payload, learned)
values (
  'server-paper',
  'srv-btc',
  '{"id":"srv-btc","name":"Servidor BTC","symbol":"BTC","status":"running","mode":"intraday","maxLeverage":10,"server":true,"decisions":[],"stats":{"trades":0,"wins":0,"losses":0,"totalPnl":0},"positions":[],"trades":[],"knowledge":[],"activity":"Esperando la primera vela cerrada del servidor."}'::jsonb,
  '{}'::jsonb
)
on conflict (client_id, bot_id) do nothing;

comment on table public.training_runs is 'Walk-forward short training summaries. Paper only.';
comment on table public.server_decisions is 'One row per server bot and closed 15m candle. Idempotent.';
