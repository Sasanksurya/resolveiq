-- Q7. Which companies receive the most complaints?
-- Top 15 with their share and the running (cumulative) share.
WITH by_company AS (
    SELECT
        company,
        count(*) AS complaints,
        100.0 * count(*) / sum(count(*)) OVER () AS pct
    FROM cfpb_complaints
    GROUP BY company
)
SELECT
    row_number() OVER (ORDER BY complaints DESC, company) AS rank,
    company,
    complaints,
    round(pct, 2)                                                    AS pct_of_total,
    round(sum(pct) OVER (ORDER BY complaints DESC, company), 2)      AS cumulative_pct
FROM by_company
ORDER BY complaints DESC, company
LIMIT 15;
