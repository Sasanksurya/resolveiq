-- Q8. Where do complaints come from?
-- Top 15 states/territories by volume, plus a summary row for blanks.
(
    SELECT
        state,
        count(*)                                           AS complaints,
        round(100.0 * count(*) / (SELECT count(*) FROM cfpb_complaints), 2) AS pct_of_total
    FROM cfpb_complaints
    WHERE nullif(trim(state), '') IS NOT NULL
    GROUP BY state
    ORDER BY complaints DESC
    LIMIT 15
)
UNION ALL
SELECT
    '(blank)',
    count(*),
    round(100.0 * count(*) / (SELECT count(*) FROM cfpb_complaints), 2)
FROM cfpb_complaints
WHERE nullif(trim(state), '') IS NULL;

-- How many distinct state codes appear at all?
SELECT count(DISTINCT state) AS distinct_state_codes
FROM cfpb_complaints
WHERE nullif(trim(state), '') IS NOT NULL;
