-- Q4. How do companies close complaints?
-- Share of each company_response_to_consumer value; blanks shown explicitly.
SELECT
    coalesce(nullif(trim(company_response_to_consumer), ''), '(blank)') AS company_response,
    count(*)                                                            AS complaints,
    round(100.0 * count(*) / sum(count(*)) OVER (), 2)                  AS pct_of_total
FROM cfpb_complaints
GROUP BY 1
ORDER BY complaints DESC;
