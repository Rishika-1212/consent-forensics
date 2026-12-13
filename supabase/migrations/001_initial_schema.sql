-- Consent-Forensics (DarkPattern-Court) - initial schema
-- Relational audit evidence + Supabase Storage bucket for frames, overlays and dossiers.
-- Idempotent: safe to re-run.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------- helpers

create or replace function public.touch_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

-- ---------------------------------------------------------------- audits

create table if not exists public.audits (
  id                       text primary key
                           check (id ~ '^[a-z0-9][a-z0-9-]{2,63}$'),
  session_title            text not null check (char_length(session_title) between 1 and 160),
  input_type               text not null check (input_type in ('images', 'video', 'preset')),
  is_reference_case        boolean not null default false,
  preset_version           text,
  choice_asymmetry_index   numeric(4, 2) not null check (choice_asymmetry_index between 1 and 10),
  accept_clicks            integer not null check (accept_clicks >= 0),
  decline_clicks           integer not null check (decline_clicks >= 0),
  click_depth_disparity    integer generated always as (decline_clicks - accept_clicks) stored,
  initial_price_inr        numeric(14, 2) check (initial_price_inr >= 0),
  final_price_inr          numeric(14, 2) check (final_price_inr >= 0),
  price_drift_inr          numeric(14, 2) not null default 0,
  cai_breakdown            jsonb not null,
  edges                    jsonb not null default '[]'::jsonb check (jsonb_typeof(edges) = 'array'),
  consumer_summary_en      text not null,
  consumer_summary_hi      text not null,
  engines                  jsonb not null,
  dossier_storage_path     text,
  dossier_sha256           text check (dossier_sha256 is null or dossier_sha256 ~ '^[0-9a-f]{64}$'),
  audit_record_sha256      text not null check (audit_record_sha256 ~ '^[0-9a-f]{64}$'),
  created_at               timestamptz not null default now(),
  updated_at               timestamptz not null default now()
);

comment on table public.audits is 'One forensic audit of a consent / checkout / cancellation journey.';
comment on column public.audits.audit_record_sha256 is 'SHA-256 of the canonical JSON audit record (tamper evidence).';

create index if not exists audits_created_at_idx on public.audits (created_at desc);
create index if not exists audits_reference_idx on public.audits (is_reference_case) where is_reference_case;

drop trigger if exists audits_touch_updated_at on public.audits;
create trigger audits_touch_updated_at
  before update on public.audits
  for each row execute function public.touch_updated_at();

-- ---------------------------------------------------------------- audit_frames

create table if not exists public.audit_frames (
  id                       bigint generated always as identity primary key,
  audit_id                 text not null references public.audits (id) on delete cascade,
  screen_index             smallint not null check (screen_index between 0 and 63),
  screen_label             text not null,
  filename                 text not null,
  source_sha256            char(64) not null check (source_sha256 ~ '^[0-9a-f]{64}$'),
  sha256_hash              char(64) not null check (sha256_hash ~ '^[0-9a-f]{64}$'),
  width_px                 integer not null check (width_px > 0),
  height_px                integer not null check (height_px > 0),
  storage_path             text not null,
  annotated_storage_path   text not null,
  elements                 jsonb not null default '[]'::jsonb check (jsonb_typeof(elements) = 'array'),
  line_items               jsonb not null default '[]'::jsonb check (jsonb_typeof(line_items) = 'array'),
  step_total_inr           numeric(14, 2) check (step_total_inr >= 0),
  created_at               timestamptz not null default now(),
  constraint audit_frames_audit_screen_uniq unique (audit_id, screen_index)
);

create index if not exists audit_frames_audit_idx on public.audit_frames (audit_id);
create index if not exists audit_frames_sha256_idx on public.audit_frames (sha256_hash);

-- ---------------------------------------------------------------- detected_violations

create table if not exists public.detected_violations (
  id                       bigint generated always as identity primary key,
  audit_id                 text not null references public.audits (id) on delete cascade,
  ordinal                  smallint not null check (ordinal >= 1),
  clause_id                smallint not null check (clause_id between 1 and 13),
  category                 text not null,
  ccpa_citation            text not null,
  dpdp_citation            text,
  severity                 text not null check (severity in ('low', 'medium', 'high', 'critical')),
  confidence               numeric(4, 3) not null check (confidence between 0 and 1),
  frame_index              smallint not null check (frame_index >= 0),
  plain_english            text not null,
  hindi_summary            text not null,
  bbox                     jsonb check (bbox is null or jsonb_typeof(bbox) = 'object'),
  created_at               timestamptz not null default now(),
  constraint detected_violations_audit_ordinal_uniq unique (audit_id, ordinal)
);

create index if not exists detected_violations_audit_idx on public.detected_violations (audit_id);
create index if not exists detected_violations_clause_idx on public.detected_violations (clause_id);

-- ---------------------------------------------------------------- benchmark_runs

create table if not exists public.benchmark_runs (
  id                       uuid primary key default gen_random_uuid(),
  engine                   text not null,
  model                    text not null,
  n_cases                  integer not null check (n_cases >= 0),
  precision                numeric(6, 5) not null check (precision between 0 and 1),
  recall                   numeric(6, 5) not null check (recall between 0 and 1),
  f1                       numeric(6, 5) not null check (f1 between 0 and 1),
  mean_latency_ms          numeric(12, 3) not null check (mean_latency_ms >= 0),
  p95_latency_ms           numeric(12, 3) not null check (p95_latency_ms >= 0),
  per_clause               jsonb not null default '{}'::jsonb,
  cases                    jsonb not null default '[]'::jsonb,
  report                   jsonb,
  notes                    text not null default '',
  created_at               timestamptz not null default now()
);

alter table public.benchmark_runs add column if not exists report jsonb;

create index if not exists benchmark_runs_created_at_idx on public.benchmark_runs (created_at desc);

-- ---------------------------------------------------------------- atomic persistence RPC

create or replace function public.persist_audit(p_audit jsonb, p_frames jsonb, p_violations jsonb)
returns text
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
  v_id text := p_audit ->> 'id';
begin
  if v_id is null then
    raise exception 'persist_audit: p_audit.id is required' using errcode = '22023';
  end if;
  if jsonb_typeof(coalesce(p_frames, '[]'::jsonb)) <> 'array'
     or jsonb_typeof(coalesce(p_violations, '[]'::jsonb)) <> 'array' then
    raise exception 'persist_audit: frames and violations must be JSON arrays' using errcode = '22023';
  end if;

  insert into public.audits (
    id, session_title, input_type, is_reference_case, preset_version,
    choice_asymmetry_index, accept_clicks, decline_clicks,
    initial_price_inr, final_price_inr, price_drift_inr,
    cai_breakdown, edges, consumer_summary_en, consumer_summary_hi, engines,
    dossier_storage_path, dossier_sha256, audit_record_sha256, created_at
  )
  select
    r.id, r.session_title, r.input_type, coalesce(r.is_reference_case, false), r.preset_version,
    r.choice_asymmetry_index, r.accept_clicks, r.decline_clicks,
    r.initial_price_inr, r.final_price_inr, coalesce(r.price_drift_inr, 0),
    r.cai_breakdown, coalesce(r.edges, '[]'::jsonb), r.consumer_summary_en, r.consumer_summary_hi, r.engines,
    r.dossier_storage_path, r.dossier_sha256, r.audit_record_sha256, coalesce(r.created_at, now())
  from jsonb_populate_record(null::public.audits, p_audit) as r
  on conflict (id) do update set
    session_title          = excluded.session_title,
    input_type             = excluded.input_type,
    is_reference_case      = excluded.is_reference_case,
    preset_version         = excluded.preset_version,
    choice_asymmetry_index = excluded.choice_asymmetry_index,
    accept_clicks          = excluded.accept_clicks,
    decline_clicks         = excluded.decline_clicks,
    initial_price_inr      = excluded.initial_price_inr,
    final_price_inr        = excluded.final_price_inr,
    price_drift_inr        = excluded.price_drift_inr,
    cai_breakdown          = excluded.cai_breakdown,
    edges                  = excluded.edges,
    consumer_summary_en    = excluded.consumer_summary_en,
    consumer_summary_hi    = excluded.consumer_summary_hi,
    engines                = excluded.engines,
    dossier_storage_path   = excluded.dossier_storage_path,
    dossier_sha256         = excluded.dossier_sha256,
    audit_record_sha256    = excluded.audit_record_sha256,
    created_at             = excluded.created_at;

  delete from public.audit_frames where audit_id = v_id;
  insert into public.audit_frames (
    audit_id, screen_index, screen_label, filename, source_sha256, sha256_hash,
    width_px, height_px, storage_path, annotated_storage_path, elements, line_items, step_total_inr
  )
  select
    v_id, f.screen_index, f.screen_label, f.filename, f.source_sha256, f.sha256_hash,
    f.width_px, f.height_px, f.storage_path, f.annotated_storage_path,
    coalesce(f.elements, '[]'::jsonb), coalesce(f.line_items, '[]'::jsonb), f.step_total_inr
  from jsonb_populate_recordset(null::public.audit_frames, coalesce(p_frames, '[]'::jsonb)) as f;

  delete from public.detected_violations where audit_id = v_id;
  insert into public.detected_violations (
    audit_id, ordinal, clause_id, category, ccpa_citation, dpdp_citation, severity,
    confidence, frame_index, plain_english, hindi_summary, bbox
  )
  select
    v_id, v.ordinal, v.clause_id, v.category, v.ccpa_citation, v.dpdp_citation, v.severity,
    v.confidence, v.frame_index, v.plain_english, v.hindi_summary, v.bbox
  from jsonb_populate_recordset(null::public.detected_violations, coalesce(p_violations, '[]'::jsonb)) as v;

  return v_id;
end;
$$;

revoke all on function public.persist_audit(jsonb, jsonb, jsonb) from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on function public.persist_audit(jsonb, jsonb, jsonb) from anon';
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    execute 'revoke all on function public.persist_audit(jsonb, jsonb, jsonb) from authenticated';
  end if;
  if exists (select 1 from pg_roles where rolname = 'service_role') then
    execute 'grant execute on function public.persist_audit(jsonb, jsonb, jsonb) to service_role';
  end if;
end;
$$;

-- ---------------------------------------------------------------- row level security
-- The API uses the service-role key (bypasses RLS). Clients never talk to these
-- tables directly, so anon/authenticated get no policies (deny by default),
-- except read access to the public reference case studies.

alter table public.audits              enable row level security;
alter table public.audit_frames        enable row level security;
alter table public.detected_violations enable row level security;
alter table public.benchmark_runs      enable row level security;

drop policy if exists "reference audits are publicly readable" on public.audits;
create policy "reference audits are publicly readable"
  on public.audits for select
  to anon, authenticated
  using (is_reference_case);

drop policy if exists "reference frames are publicly readable" on public.audit_frames;
create policy "reference frames are publicly readable"
  on public.audit_frames for select
  to anon, authenticated
  using (exists (select 1 from public.audits a where a.id = audit_id and a.is_reference_case));

drop policy if exists "reference violations are publicly readable" on public.detected_violations;
create policy "reference violations are publicly readable"
  on public.detected_violations for select
  to anon, authenticated
  using (exists (select 1 from public.audits a where a.id = audit_id and a.is_reference_case));

-- ---------------------------------------------------------------- storage bucket + policies

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'forensic-evidence',
  'forensic-evidence',
  false,
  31457280,
  array['image/png', 'application/pdf']
)
on conflict (id) do update set
  public             = excluded.public,
  file_size_limit    = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

drop policy if exists "forensic-evidence: service role manages objects" on storage.objects;
create policy "forensic-evidence: service role manages objects"
  on storage.objects for all
  to service_role
  using (bucket_id = 'forensic-evidence')
  with check (bucket_id = 'forensic-evidence');

drop policy if exists "forensic-evidence: reference evidence is readable" on storage.objects;
create policy "forensic-evidence: reference evidence is readable"
  on storage.objects for select
  to anon, authenticated
  using (
    bucket_id = 'forensic-evidence'
    and (storage.foldername(name))[1] = 'audits'
    and exists (
      select 1 from public.audits a
      where a.id = (storage.foldername(name))[2] and a.is_reference_case
    )
  );
