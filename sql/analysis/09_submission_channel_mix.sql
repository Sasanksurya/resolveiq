-- Q9. Through which channel were complaints submitted?
SELECT
    coalesce(nullif(trim(submitted_via), ''), '(blank)') AS submitted_via,
    count(*)                                             AS complaints,
    round(100.0 * count(*) / sum(count(*)) OVER (), 2)   AS pct_of_total
FROM cfpb_complaints
GROUP BY 1
ORDER BY complaints DESC;
