-- Łącznik database schema (SQLite). All timestamps are UTC, ISO 8601 "YYYY-MM-DD HH:MM:SS".

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Organization tree: an organization can have a parent (e.g. district staff under city staff).
CREATE TABLE IF NOT EXISTS organizations (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    kind      TEXT NOT NULL DEFAULT 'staff',  -- staff | ngo | fire_brigade | municipality | other
    parent_id INTEGER REFERENCES organizations(id)
);

-- Cluster = functional sector (UN cluster idea): Shelter & care, Health, Logistics ...
CREATE TABLE IF NOT EXISTS clusters (
    id        INTEGER PRIMARY KEY,
    org_id    INTEGER NOT NULL REFERENCES organizations(id),
    name      TEXT NOT NULL,
    sector    TEXT NOT NULL,                  -- shelter | health | logistics | wash | food | other
    lead_id   INTEGER REFERENCES people(id)
);

-- Team = small unit of people with one leader, belongs to one cluster.
CREATE TABLE IF NOT EXISTS teams (
    id         INTEGER PRIMARY KEY,
    cluster_id INTEGER NOT NULL REFERENCES clusters(id),
    name       TEXT NOT NULL,
    leader_id  INTEGER REFERENCES people(id)
);

CREATE TABLE IF NOT EXISTS people (
    id                 INTEGER PRIMARY KEY,
    org_id             INTEGER NOT NULL REFERENCES organizations(id),
    team_id            INTEGER REFERENCES teams(id),
    role               TEXT NOT NULL CHECK (role IN ('supervisor','volunteer')),
    full_name          TEXT NOT NULL,
    phone              TEXT,
    email              TEXT,
    address            TEXT,
    emergency_name     TEXT,
    emergency_phone    TEXT,
    driving_license    TEXT,                  -- categories, e.g. "B,C"
    blood_type         TEXT,                  -- special-category data: never sent to an AI model
    allergies          TEXT,                  -- special-category data: never sent to an AI model
    languages          TEXT NOT NULL DEFAULT 'pl',  -- comma separated codes: pl,en,uk,ru,de
    ui_lang            TEXT NOT NULL DEFAULT 'pl',
    status             TEXT NOT NULL DEFAULT 'available'
                       CHECK (status IN ('available','on_shift','off','unavailable')),
    self_fatigue       INTEGER CHECK (self_fatigue BETWEEN 1 AND 5),
    self_fatigue_at    TEXT,
    pin_hash           TEXT NOT NULL,
    notes              TEXT,
    active             INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS skills (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL DEFAULT 'general',
    description TEXT
);

-- A skill held by a person. Only a supervisor can grant (directly, by training or by verified certificate).
CREATE TABLE IF NOT EXISTS person_skills (
    id          INTEGER PRIMARY KEY,
    person_id   INTEGER NOT NULL REFERENCES people(id),
    skill_id    INTEGER NOT NULL REFERENCES skills(id),
    level       INTEGER NOT NULL DEFAULT 1 CHECK (level BETWEEN 1 AND 3),
    source      TEXT NOT NULL DEFAULT 'staff',  -- staff | training | certificate
    source_id   INTEGER,
    granted_by  INTEGER REFERENCES people(id),
    granted_at  TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at  TEXT,
    UNIQUE (person_id, skill_id)
);

CREATE TABLE IF NOT EXISTS certificates (
    id          INTEGER PRIMARY KEY,
    person_id   INTEGER NOT NULL REFERENCES people(id),
    name        TEXT NOT NULL,
    issuer      TEXT,
    number      TEXT,
    issued_on   TEXT,
    expires_on  TEXT,
    skill_id    INTEGER REFERENCES skills(id),
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','verified','rejected')),
    verified_by INTEGER REFERENCES people(id),
    verified_at TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS trainings (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,
    description   TEXT,
    skill_id      INTEGER REFERENCES skills(id),   -- skill granted on "passed"
    skill_level   INTEGER NOT NULL DEFAULT 1,
    validity_days INTEGER,                         -- NULL = does not expire
    instructor_id INTEGER REFERENCES people(id),
    starts_at     TEXT,
    duration_h    REAL NOT NULL DEFAULT 1,
    location      TEXT,
    capacity      INTEGER,
    status        TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','done','cancelled')),
    created_by    INTEGER REFERENCES people(id),
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS training_enrollments (
    id          INTEGER PRIMARY KEY,
    training_id INTEGER NOT NULL REFERENCES trainings(id),
    person_id   INTEGER NOT NULL REFERENCES people(id),
    status      TEXT NOT NULL DEFAULT 'enrolled' CHECK (status IN ('enrolled','passed','failed','absent')),
    marked_by   INTEGER REFERENCES people(id),
    marked_at   TEXT,
    UNIQUE (training_id, person_id)
);

-- Declared availability windows (volunteers). No rows = no declared limits.
CREATE TABLE IF NOT EXISTS availability (
    id        INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id),
    starts_at TEXT NOT NULL,
    ends_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY,
    org_id      INTEGER NOT NULL REFERENCES organizations(id),
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'operation',  -- operation | exercise | programme
    description TEXT,
    area        TEXT,
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('planned','active','closed')),
    starts_at   TEXT NOT NULL DEFAULT (datetime('now')),
    ends_at     TEXT,                              -- NULL = open-ended
    lead_id     INTEGER REFERENCES people(id),
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_teams (
    project_id INTEGER NOT NULL REFERENCES projects(id),
    team_id    INTEGER NOT NULL REFERENCES teams(id),
    PRIMARY KEY (project_id, team_id)
);

-- Official PSP refuge points ("Punkty schronienia w Polsce", KG PSP, CC BY 4.0). Reference data only.
CREATE TABLE IF NOT EXISTS shelters (
    id           TEXT PRIMARY KEY,                -- "Identyfikator publiczny", e.g. OZO-6D94271C9708
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    address      TEXT,
    gmina        TEXT,
    powiat       TEXT,
    voivodeship  TEXT,
    availability TEXT,                            -- Całodobowa | Określone godziny | Na żądanie
    source       TEXT NOT NULL                    -- official-csv:<date> | snapshot:<date>
);
CREATE INDEX IF NOT EXISTS idx_shelters_lat_lon ON shelters(lat, lon);

-- A site = a shelter activated in a project, with our own capacity and occupancy figures.
CREATE TABLE IF NOT EXISTS sites (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id),
    shelter_id  TEXT REFERENCES shelters(id),     -- NULL for an ad-hoc site (e.g. school gym)
    name        TEXT NOT NULL,
    address     TEXT,
    lat         REAL,
    lon         REAL,
    capacity    INTEGER NOT NULL,
    occupancy   INTEGER NOT NULL DEFAULT 0,
    vulnerable  INTEGER NOT NULL DEFAULT 0,       -- elderly, children, people with medical needs
    team_id     INTEGER REFERENCES teams(id),
    manager_id  INTEGER REFERENCES people(id),
    power       TEXT NOT NULL DEFAULT 'grid' CHECK (power IN ('grid','generator','none')),
    heating     INTEGER NOT NULL DEFAULT 1,
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','full','closed')),
    opened_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS occupancy_reports (
    id         INTEGER PRIMARY KEY,
    site_id    INTEGER NOT NULL REFERENCES sites(id),
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    occupancy  INTEGER NOT NULL,
    vulnerable INTEGER NOT NULL DEFAULT 0,
    reporter_id INTEGER REFERENCES people(id),
    note       TEXT,
    log_id     INTEGER REFERENCES log(id)
);

CREATE TABLE IF NOT EXISTS tasks (
    id             INTEGER PRIMARY KEY,
    project_id     INTEGER NOT NULL REFERENCES projects(id),
    site_id        INTEGER REFERENCES sites(id),
    title          TEXT NOT NULL,
    description    TEXT,
    required_skill_id INTEGER REFERENCES skills(id),
    language       TEXT,                          -- language the assignee should speak, e.g. 'uk'
    severity       INTEGER NOT NULL DEFAULT 3 CHECK (severity BETWEEN 1 AND 5),
    people_affected INTEGER NOT NULL DEFAULT 0,
    vulnerable     INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open','assigned','in_progress','done','cancelled')),
    assignee_id    INTEGER REFERENCES people(id),
    team_id        INTEGER REFERENCES teams(id),
    due_at         TEXT,
    created_by     INTEGER REFERENCES people(id),
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS shifts (
    id                INTEGER PRIMARY KEY,
    project_id        INTEGER NOT NULL REFERENCES projects(id),
    site_id           INTEGER REFERENCES sites(id),
    title             TEXT NOT NULL,
    required_skill_id INTEGER REFERENCES skills(id),
    language          TEXT,
    starts_at         TEXT NOT NULL,
    ends_at           TEXT NOT NULL,
    headcount         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS shift_assignments (
    id          INTEGER PRIMARY KEY,
    shift_id    INTEGER NOT NULL REFERENCES shifts(id),
    person_id   INTEGER NOT NULL REFERENCES people(id),
    status      TEXT NOT NULL DEFAULT 'assigned' CHECK (status IN ('assigned','cancelled','done')),
    assigned_by TEXT,                             -- person id, 'ai:<proposal>' or 'rules:<proposal>'
    assigned_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Actual worked time (check-in / check-out). ends_at NULL = on duty now.
CREATE TABLE IF NOT EXISTS work_sessions (
    id         INTEGER PRIMARY KEY,
    person_id  INTEGER NOT NULL REFERENCES people(id),
    project_id INTEGER REFERENCES projects(id),
    shift_id   INTEGER REFERENCES shifts(id),
    starts_at  TEXT NOT NULL,
    ends_at    TEXT
);

CREATE TABLE IF NOT EXISTS warehouses (
    id      INTEGER PRIMARY KEY,
    org_id  INTEGER NOT NULL REFERENCES organizations(id),
    name    TEXT NOT NULL,
    address TEXT,
    lat     REAL,
    lon     REAL
);

CREATE TABLE IF NOT EXISTS items (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL,                 -- water | food | medical | shelter | fuel | hygiene | equipment
    unit           TEXT NOT NULL,                 -- L, pcs, ration ...
    priority_class INTEGER NOT NULL DEFAULT 3 CHECK (priority_class BETWEEN 1 AND 4),  -- 1 = life-critical
    per_person_day REAL,                          -- consumption model for forecasts (NULL = not modelled)
    vulnerable_only INTEGER NOT NULL DEFAULT 0    -- 1 = consumption scales with vulnerable people only
);

-- Stock lot at a location (warehouse or site), FEFO by expires_on.
CREATE TABLE IF NOT EXISTS stock_lots (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL REFERENCES items(id),
    location_kind TEXT NOT NULL CHECK (location_kind IN ('warehouse','site')),
    location_id   INTEGER NOT NULL,
    qty           REAL NOT NULL CHECK (qty >= 0),
    expires_on    TEXT,                           -- YYYY-MM-DD or NULL
    lot_code      TEXT,
    received_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_lots_loc ON stock_lots(location_kind, location_id, item_id);

CREATE TABLE IF NOT EXISTS stock_moves (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    item_id    INTEGER NOT NULL REFERENCES items(id),
    lot_id     INTEGER REFERENCES stock_lots(id),
    kind       TEXT NOT NULL CHECK (kind IN ('receive','transfer','consume','dispose','adjust','refuel')),
    from_kind  TEXT, from_id INTEGER,
    to_kind    TEXT, to_id INTEGER,
    qty        REAL NOT NULL,
    project_id INTEGER REFERENCES projects(id),
    actor_id   INTEGER REFERENCES people(id),
    log_id     INTEGER REFERENCES log(id)
);

CREATE TABLE IF NOT EXISTS reservations (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL REFERENCES items(id),
    qty           REAL NOT NULL CHECK (qty > 0),
    warehouse_id  INTEGER NOT NULL REFERENCES warehouses(id),
    site_id       INTEGER REFERENCES sites(id),
    project_id    INTEGER REFERENCES projects(id),
    priority      INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),  -- 5 = most urgent
    needed_by     TEXT,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','fulfilled','cancelled')),
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS assets (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    kind           TEXT NOT NULL,                 -- generator | vehicle | radio | heater | pump | other
    serial         TEXT,
    status         TEXT NOT NULL DEFAULT 'available'
                   CHECK (status IN ('available','in_use','maintenance','lost')),
    location_kind  TEXT CHECK (location_kind IN ('warehouse','site')),
    location_id    INTEGER,
    project_id     INTEGER REFERENCES projects(id),
    team_id        INTEGER REFERENCES teams(id),
    fuel_capacity_l REAL,
    fuel_level_l   REAL,                          -- level measured at fuel_at
    fuel_at        TEXT,
    fuel_rate_lph  REAL,                          -- litres per hour under typical load
    notes          TEXT
);

-- The single project log. Every entry is hash-chained ("black box"): editing a past
-- row breaks the chain and /log shows where. Reports cite these ids as [#id].
CREATE TABLE IF NOT EXISTS log (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    project_id  INTEGER REFERENCES projects(id),
    kind        TEXT NOT NULL,   -- comm | status | task | people | resource | shelter | training | ai | system
    actor_id    INTEGER REFERENCES people(id),
    actor_label TEXT NOT NULL,
    text        TEXT NOT NULL,
    data        TEXT,            -- JSON
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_log_project ON log(project_id, id);

CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY,
    person_id  INTEGER NOT NULL REFERENCES people(id),
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    level      TEXT NOT NULL DEFAULT 'info' CHECK (level IN ('info','warning','critical')),
    title      TEXT NOT NULL,
    body       TEXT,
    link       TEXT,
    log_id     INTEGER REFERENCES log(id),
    read_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_notif_person ON notifications(person_id, read_at);

-- Every write an AI agent (or the rule planner) wants to make becomes a proposal first.
-- Several supervisors per project (incident) and several projects per supervisor.
CREATE TABLE IF NOT EXISTS project_supervisors (
    project_id INTEGER NOT NULL REFERENCES projects(id),
    person_id  INTEGER NOT NULL REFERENCES people(id),
    added_at   TEXT,
    PRIMARY KEY (project_id, person_id)
);

CREATE TABLE IF NOT EXISTS proposals (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (datetime('now')),
    run_id      TEXT,
    source      TEXT NOT NULL,         -- agent name, 'autopilot' or 'rules'
    actor_id    INTEGER REFERENCES people(id),
    tool        TEXT NOT NULL,
    args        TEXT NOT NULL,         -- JSON
    summary     TEXT NOT NULL,
    rationale   TEXT,
    risk        TEXT NOT NULL,
    dedupe_key  TEXT,
    guard       TEXT,                  -- JSON list of violations (empty = passed)
    verdicts    TEXT,                  -- JSON list of {verifier, model, verdict, reason}
    status      TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft','pending','executed','rejected','failed','blocked')),
    origin      TEXT NOT NULL DEFAULT 'ai',  -- human (a supervisor's own command) | ai (a model chose) | suggestion
    decided_by  TEXT,
    decided_at  TEXT,
    result      TEXT,                  -- JSON
    log_id      INTEGER REFERENCES log(id)
);
CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status);

-- Decision trace: one row per AI request and its ordered steps (see lacznik/ai/trace.py).
CREATE TABLE IF NOT EXISTS ai_runs (
    run_id      TEXT PRIMARY KEY,
    ts          TEXT NOT NULL,
    finished_at TEXT,
    source      TEXT NOT NULL,         -- chat | acp | autopilot | rules
    actor_id    INTEGER REFERENCES people(id),
    actor_label TEXT,
    project_id  INTEGER REFERENCES projects(id),
    request     TEXT NOT NULL,
    agents      TEXT,                  -- JSON list
    language    TEXT,
    mode        TEXT,                  -- ai | rules
    answer      TEXT,
    digest      TEXT,                  -- SHA-256 of the steps; copied into the hash-chained log
    log_id      INTEGER REFERENCES log(id),
    session_id  TEXT                   -- chat session, so an incident opened from a chat becomes its project
);
CREATE INDEX IF NOT EXISTS idx_ai_runs_ts ON ai_runs(ts);

CREATE TABLE IF NOT EXISTS ai_steps (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES ai_runs(run_id),
    seq         INTEGER NOT NULL,
    ts          TEXT NOT NULL,
    agent       TEXT,
    kind        TEXT NOT NULL,         -- route | thought | read | proposal | verify | revise | decision | answer | mode
    tool        TEXT,
    proposal_id INTEGER,
    model       TEXT,
    content     TEXT NOT NULL          -- JSON
);
CREATE INDEX IF NOT EXISTS idx_ai_steps_run ON ai_steps(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_proposals_run ON proposals(run_id);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL REFERENCES projects(id),
    ts          TEXT NOT NULL DEFAULT (datetime('now')),
    lang        TEXT NOT NULL,
    summary     TEXT NOT NULL,         -- JSON list of {text, cites, supported}
    method      TEXT NOT NULL,         -- model name or 'rules'
    last_log_id INTEGER,
    log_id      INTEGER REFERENCES log(id)
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    person_id  INTEGER NOT NULL REFERENCES people(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    ts         TEXT NOT NULL DEFAULT (datetime('now')),
    role       TEXT NOT NULL,          -- user | assistant
    content    TEXT NOT NULL
);
