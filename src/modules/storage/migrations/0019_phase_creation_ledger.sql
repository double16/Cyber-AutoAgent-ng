CREATE TABLE IF NOT EXISTS phase_creation_ledger (
    logical_target TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    phase_id INTEGER NOT NULL,
    last_attempted_fingerprint TEXT,
    exhausted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (logical_target, operation_id, phase_id),
    FOREIGN KEY (logical_target, operation_id)
        REFERENCES operations(logical_target, operation_id)
);
