-- What Audible lists for an ID: how long the edition is and who reads it. Keyed by ID, so each is
-- asked once however many books carry it. A NULL runtime records that the source had no answer.
CREATE TABLE listed_editions (
    asin       TEXT PRIMARY KEY,
    runtime_ms INTEGER,
    narrators  TEXT NOT NULL DEFAULT '[]'
);
