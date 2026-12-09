-- RB-IOS 2026 joins the clause index: allow the new rule value. RB-IOS 2021 stays,
-- for complaints received before 1 July 2026. Touches only riq.rbi_chunks (a derived
-- index rebuilt from config/rbi_clauses.yaml); cases and the audit log are not changed.
ALTER TABLE riq.rbi_chunks DROP CONSTRAINT IF EXISTS rbi_chunks_rule_check;
ALTER TABLE riq.rbi_chunks ADD CONSTRAINT rbi_chunks_rule_check
    CHECK (rule IN ('TAT_2019', 'LIABILITY_2017', 'IOS_2021', 'IOS_2026'));
