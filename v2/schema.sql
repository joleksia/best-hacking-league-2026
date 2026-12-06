-- Łącznik v2 schema. One file, no migrations framework. See docs/TREE.md for the rules that use these tables.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (           -- fatigue rules and switches, editable in the portal
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS people (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    phone         TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'volunteer' CHECK (role IN ('supervisor', 'volunteer')),
    pin_hash      TEXT,
    languages     TEXT NOT NULL DEFAULT 'pl',     -- comma-separated codes
    duty          TEXT NOT NULL DEFAULT 'off' CHECK (duty IN ('on', 'off', 'resting')),
    resting_until TEXT,                           -- ISO time, only when duty = 'resting'
    self_tired    INTEGER CHECK (self_tired BETWEEN 1 AND 5),
    self_tired_at TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    emergency_contact TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS person_skills (
    person_id INTEGER NOT NULL REFERENCES people(id),
    skill     TEXT NOT NULL,                      -- plain name, e.g. 'first aid', 'driver'
    level     INTEGER NOT NULL DEFAULT 1 CHECK (level BETWEEN 1 AND 3),
    PRIMARY KEY (person_id, skill)
);

CREATE TABLE IF NOT EXISTS duty_log (           -- on-duty intervals; the source for fatigue
    id        INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id),
    started   TEXT NOT NULL,
    ended     TEXT                                -- NULL while on duty
);

CREATE TABLE IF NOT EXISTS incidents (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    type       TEXT NOT NULL DEFAULT 'other',     -- flood, fire, evacuation, other
    location   TEXT,
    lat        REAL,
    lon        REAL,
    status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'closed')),
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    closed_at  TEXT
);

CREATE TABLE IF NOT EXISTS incident_members (
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    person_id   INTEGER NOT NULL REFERENCES people(id),
    role        TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('lead', 'supervisor', 'member')),
    PRIMARY KEY (incident_id, person_id)
);

CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY,
    incident_id  INTEGER NOT NULL REFERENCES incidents(id),
    title        TEXT NOT NULL,
    skill        TEXT,                            -- required skill, optional
    language     TEXT,                            -- required language, optional
    type         TEXT NOT NULL DEFAULT 'job' CHECK (type IN ('ongoing', 'job', 'taper')),
    headcount    INTEGER NOT NULL DEFAULT 1,
    rotation_h   REAL,                            -- ongoing tasks: hand over before this many hours
    place        TEXT,
    status       TEXT NOT NULL DEFAULT 'open'
                 CHECK (status IN ('open', 'staffed', 'unattended', 'overdue', 'done')),
    checked_at   TEXT,                            -- when the last check card was sent
    next_action_at TEXT,                          -- autopilot's next step if nobody answers (overdue/extend/taper)
    started_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    estimate_h   REAL,                            -- optional estimated duration
    expected_end TEXT,                            -- started_at + estimate, moved by extensions
    extensions   INTEGER NOT NULL DEFAULT 0,      -- extensions so far (logged as confirmed or automatic)
    done_at      TEXT
);

CREATE TABLE IF NOT EXISTS assignments (
    id          INTEGER PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES tasks(id),
    person_id   INTEGER NOT NULL REFERENCES people(id),
    is_lead     INTEGER NOT NULL DEFAULT 0,
    assigned_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    ended_at    TEXT                              -- NULL while active
);
CREATE INDEX IF NOT EXISTS ix_assignments_active ON assignments(person_id) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS places (             -- warehouses, shelters, points where stock or assets sit
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL DEFAULT 'warehouse',
    incident_id INTEGER REFERENCES incidents(id),
    lat         REAL,
    lon         REAL
);

CREATE TABLE IF NOT EXISTS items (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    unit      TEXT NOT NULL DEFAULT 'pcs',
    min_level REAL NOT NULL DEFAULT 0              -- alert below this, per place
);

CREATE TABLE IF NOT EXISTS stock (
    item_id  INTEGER NOT NULL REFERENCES items(id),
    place_id INTEGER NOT NULL REFERENCES places(id),
    qty      REAL NOT NULL DEFAULT 0 CHECK (qty >= 0),
    PRIMARY KEY (item_id, place_id)
);

CREATE TABLE IF NOT EXISTS assets (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE,
    kind     TEXT NOT NULL,                       -- vehicle, generator, pump, other
    place_id INTEGER REFERENCES places(id),
    status   TEXT NOT NULL DEFAULT 'ok',          -- ok, in use, broken
    note     TEXT                                 -- e.g. fuel level
);

CREATE TABLE IF NOT EXISTS victims (            -- shown as a field on the incident page, not its own page
    id          INTEGER PRIMARY KEY,
    incident_id INTEGER REFERENCES incidents(id),
    name        TEXT,                             -- optional: counts work without names
    status      TEXT NOT NULL DEFAULT 'injured'
                CHECK (status IN ('injured', 'hospitalized', 'missing', 'found', 'other')),
    place_id    INTEGER REFERENCES places(id),
    note        TEXT,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS approvals (          -- autopilot actions, big-goal plans, task check cards
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('action', 'plan', 'task_check', 'report', 'completion')),
    risk        TEXT NOT NULL DEFAULT 'low' CHECK (risk IN ('low', 'medium', 'high')),
    incident_id INTEGER REFERENCES incidents(id),
    recipe      TEXT,                             -- recipe name for 'action'
    args        TEXT,                             -- JSON
    summary     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'failed')),
    task_id     INTEGER REFERENCES tasks(id),    -- for task_check
    result      TEXT,                             -- JSON outcome after approval
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    decided_by  INTEGER REFERENCES people(id),
    decided_at  TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY,
    incident_id INTEGER REFERENCES incidents(id),
    level       TEXT NOT NULL CHECK (level IN ('info', 'warning', 'critical')),
    text        TEXT NOT NULL,
    key         TEXT,                             -- de-duplication, e.g. 'amber:12:duty7'
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    closed_at   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alerts_open_key ON alerts(key) WHERE closed_at IS NULL AND key IS NOT NULL;

CREATE TABLE IF NOT EXISTS log (                -- append-only record of everything that changed
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    actor_id    INTEGER REFERENCES people(id),    -- NULL = autopilot
    incident_id INTEGER,                          -- no foreign key: history outlives a deleted incident
    kind        TEXT NOT NULL,                    -- tool name or 'note', 'voice_note'
    text        TEXT NOT NULL,
    data        TEXT,                             -- JSON
    prev_hash   TEXT NOT NULL,                    -- hash chain: each entry seals the previous one
    hash        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS missing_info (       -- grouped into one completion task every completion_every_h
    id          INTEGER PRIMARY KEY,
    incident_id INTEGER REFERENCES incidents(id),
    subject     TEXT NOT NULL,                    -- 'person:12', 'item:4', 'place:3'
    field       TEXT NOT NULL,                    -- 'blood type', 'emergency contact', 'unit', ...
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    filled_at   TEXT,
    UNIQUE (subject, field)
);

CREATE TABLE IF NOT EXISTS incident_notes (     -- status notes from volunteer reports and supervisors
    id          INTEGER PRIMARY KEY,
    incident_id INTEGER NOT NULL REFERENCES incidents(id),
    person_id   INTEGER REFERENCES people(id),
    importance  TEXT NOT NULL DEFAULT 'info' CHECK (importance IN ('info', 'action', 'urgent')),
    summary     TEXT NOT NULL,
    original    TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token     TEXT PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id),
    expires   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shelters (           -- official PSP refuge points, all of Poland, read-only reference
    id           TEXT PRIMARY KEY,
    lat          REAL NOT NULL,
    lon          REAL NOT NULL,
    address      TEXT,
    availability TEXT                             -- "Całodobowa" (24 h) or "Na żądanie" (on request)
);

CREATE INDEX IF NOT EXISTS shelters_lat_lon ON shelters(lat, lon);   -- viewport queries on the map
