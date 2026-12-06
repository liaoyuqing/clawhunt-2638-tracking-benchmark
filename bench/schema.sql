-- Schema for the tracking benchmark. Fictional data only.
-- Business columns follow the project convention: id, org_id, site_id,
-- created_at, created_by, updated_at, deleted_at (soft delete).

CREATE TABLE events (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    contact_id uuid NOT NULL,
    event_id text NOT NULL,
    event_name text NOT NULL,
    occurred_at timestamptz NOT NULL,
    props jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    CONSTRAINT events_pk PRIMARY KEY (id, occurred_at),
    CONSTRAINT events_org_event_uniq UNIQUE (org_id, event_id, occurred_at)
) PARTITION BY RANGE (occurred_at);

CREATE INDEX events_contact_idx ON events (org_id, contact_id, occurred_at DESC) WHERE deleted_at IS NULL;

CREATE INDEX events_name_idx ON events (org_id, event_name, occurred_at DESC) WHERE deleted_at IS NULL;

CREATE TABLE daily_rollup (
    day date NOT NULL,
    org_id uuid NOT NULL,
    contact_id uuid NOT NULL,
    event_name text NOT NULL,
    event_count bigint NOT NULL,
    first_seen timestamptz NOT NULL,
    last_seen timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT daily_rollup_pk PRIMARY KEY (day, org_id, contact_id, event_name)
);
