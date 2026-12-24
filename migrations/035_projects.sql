-- Design projects that a master sends in WhatsApp: files, partitions with exact sizes, pictures and the result.
CREATE TABLE IF NOT EXISTS projects (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    in_mode BOOLEAN NOT NULL DEFAULT true,  -- The chat is about this project now.
    items JSONB NOT NULL DEFAULT '[]',      -- [{"number": 1, "item": {…}}], see src/projects/spec.py
    doubts JSONB NOT NULL DEFAULT '[]',     -- What the owner has to decide: ours or not.
    next_number INT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_one_open ON projects (chat_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS project_files (
    id BIGSERIAL PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('pdf', 'image')),
    name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    pages INT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, name)
);

CREATE TABLE IF NOT EXISTS project_messages (
    id BIGSERIAL PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('master', 'assistant')),
    text TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Work that takes minutes. `state` keeps what is done, so a restart goes on from there.
CREATE TABLE IF NOT EXISTS project_tasks (
    id BIGSERIAL PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('fetch', 'read', 'talk', 'show', 'document')),
    payload JSONB NOT NULL DEFAULT '{}',
    state JSONB NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts INT NOT NULL DEFAULT 0,
    run_after TIMESTAMPTZ NOT NULL DEFAULT now(),
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- One message or file makes one task, also when the same event is handled twice.
CREATE UNIQUE INDEX IF NOT EXISTS idx_project_tasks_key ON project_tasks (project_id, kind, (payload->>'key')) WHERE payload ? 'key';
CREATE INDEX IF NOT EXISTS idx_project_tasks_open ON project_tasks (run_after) WHERE status IN ('pending', 'running');

-- The key is made of the design itself, so an unchanged partition keeps its picture.
CREATE TABLE IF NOT EXISTS project_pictures (
    key TEXT PRIMARY KEY,
    job JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'rendering', 'ready', 'failed')),
    attempts INT NOT NULL DEFAULT 0,
    path TEXT,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_project_pictures_open ON project_pictures (created_at) WHERE status IN ('pending', 'rendering');

-- «В дальнейшем делай так»: a wish of the staff for all later projects. Never prices, access or messages to clients.
CREATE TABLE IF NOT EXISTS project_rules (
    id BIGSERIAL PRIMARY KEY,
    text TEXT NOT NULL CHECK (length(text) BETWEEN 5 AND 400),
    created_by BIGINT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
