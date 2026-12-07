-- In-app notifications (first use: "you were invited to a meeting").
--
-- Run once in the Supabase SQL editor for each environment (dev + prod).
-- Safe to re-run: every statement is IF NOT EXISTS.
--
-- The backend talks to Supabase with the service key, which bypasses RLS.
-- RLS is enabled with no policies so the anon/public key can never read
-- another user's notifications directly.

create table if not exists public.notifications (
    id          bigint generated always as identity primary key,
    public_id   uuid        not null default gen_random_uuid() unique,
    -- who the notification is for
    user_id     uuid        not null references public.users (public_id) on delete cascade,
    school      bigint      not null references public.schools (school_id) on delete cascade,
    -- extend this list as new notification kinds are added
    type        text        not null check (type in ('meeting_invite')),
    -- the meeting it is about; removing the meeting removes its notifications
    event_id    bigint      references public.calendar_events (id) on delete cascade,
    -- who caused it (the organizer / admin who sent the invite)
    actor       uuid        references public.users (public_id) on delete set null,
    created_at  timestamptz not null default now(),
    read_at     timestamptz,
    -- one invite notification per user per meeting
    constraint notifications_user_event_type_key unique (user_id, event_id, type)
);

-- the notification list (newest first) and the unread badge count
create index if not exists notifications_user_created_idx
    on public.notifications (user_id, created_at desc);
create index if not exists notifications_user_unread_idx
    on public.notifications (user_id)
    where read_at is null;
create index if not exists notifications_event_idx
    on public.notifications (event_id);

alter table public.notifications enable row level security;
