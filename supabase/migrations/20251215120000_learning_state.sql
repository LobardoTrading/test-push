-- Paper-trading learning state for TheRealShortShady.
-- Agents do not place live orders. This schema stores simulated trades,
-- open paper positions, per-agent knowledge, and learned parameters.
--
-- Apply in the Supabase SQL editor or with `supabase db push`.
-- Then set these environment variables (Vercel project + local shell):
--   SUPABASE_URL
--   SUPABASE_SERVICE_ROLE_KEY
-- api/learning.py reads only those variables and keeps the app on
-- browser storage when either one is missing.
--
-- Access: RLS is forced and there are no anon/authenticated policies.
-- The serverless API uses the service role, which bypasses RLS.
-- Do not expose the service role key to the browser.

create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

create table if not exists public.paper_profiles (
  client_id text primary key
    check (client_id ~ '^[A-Za-z0-9_-]{8,80}$'),
  balance numeric not null default 10000 check (balance >= 0),
  initial_balance numeric not null default 10000 check (initial_balance >= 0),
  max_positions integer not null default 3 check (max_positions between 1 and 20),
  symbol text not null default 'BTC',
  mode text not null default 'intraday',
  timeframe text not null default '15m',
  updated_at timestamptz not null default now()
);

create table if not exists public.paper_positions (
  client_id text not null references public.paper_profiles(client_id) on delete cascade,
  id text not null check (id ~ '^[A-Za-z0-9_.:-]{1,120}$'),
  payload jsonb not null,
  updated_at timestamptz not null default now(),
  primary key (client_id, id)
);

create table if not exists public.paper_trades (
  client_id text not null references public.paper_profiles(client_id) on delete cascade,
  id text not null check (id ~ '^[A-Za-z0-9_.:-]{1,120}$'),
  bot_id text not null default 'manual',
  symbol text,
  pnl numeric,
  closed_at timestamptz,
  payload jsonb not null,
  created_at timestamptz not null default now(),
  primary key (client_id, id)
);

create index if not exists paper_trades_client_closed_idx
  on public.paper_trades (client_id, closed_at desc);

create table if not exists public.agents (
  client_id text not null references public.paper_profiles(client_id) on delete cascade,
  bot_id text not null check (bot_id ~ '^[A-Za-z0-9_.:-]{1,80}$'),
  payload jsonb not null,
  learned jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now(),
  primary key (client_id, bot_id)
);

create table if not exists public.learning_snapshots (
  id bigint generated always as identity primary key,
  client_id text not null references public.paper_profiles(client_id) on delete cascade,
  bot_id text not null,
  learned jsonb not null,
  created_at timestamptz not null default now()
);

create index if not exists learning_snapshots_bot_idx
  on public.learning_snapshots (client_id, bot_id, created_at desc);

create table if not exists public.agent_runtime (
  client_id text primary key references public.paper_profiles(client_id) on delete cascade,
  autonomy jsonb not null default '{}'::jsonb,
  risk_config jsonb not null default '{}'::jsonb,
  learning_stats jsonb not null default '{}'::jsonb,
  smart_history jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

drop trigger if exists paper_profiles_updated_at on public.paper_profiles;
create trigger paper_profiles_updated_at
  before update on public.paper_profiles
  for each row execute function public.set_updated_at();

drop trigger if exists paper_positions_updated_at on public.paper_positions;
create trigger paper_positions_updated_at
  before update on public.paper_positions
  for each row execute function public.set_updated_at();

drop trigger if exists agents_updated_at on public.agents;
create trigger agents_updated_at
  before update on public.agents
  for each row execute function public.set_updated_at();

drop trigger if exists agent_runtime_updated_at on public.agent_runtime;
create trigger agent_runtime_updated_at
  before update on public.agent_runtime
  for each row execute function public.set_updated_at();

alter table public.paper_profiles enable row level security;
alter table public.paper_profiles force row level security;
alter table public.paper_positions enable row level security;
alter table public.paper_positions force row level security;
alter table public.paper_trades enable row level security;
alter table public.paper_trades force row level security;
alter table public.agents enable row level security;
alter table public.agents force row level security;
alter table public.learning_snapshots enable row level security;
alter table public.learning_snapshots force row level security;
alter table public.agent_runtime enable row level security;
alter table public.agent_runtime force row level security;

revoke all on table public.paper_profiles from anon, authenticated;
revoke all on table public.paper_positions from anon, authenticated;
revoke all on table public.paper_trades from anon, authenticated;
revoke all on table public.agents from anon, authenticated;
revoke all on table public.learning_snapshots from anon, authenticated;
revoke all on table public.agent_runtime from anon, authenticated;
revoke all on sequence public.learning_snapshots_id_seq from anon, authenticated;

comment on table public.paper_profiles is 'One paper account per browser client id. No live exchange orders.';
comment on table public.paper_trades is 'Closed simulated trades used by the learning loop.';
comment on table public.agents is 'Lab agents. payload is the bot; learned holds confidence, TP/SL and pattern weights.';
comment on table public.learning_snapshots is 'Append-only history of agent retrains.';
