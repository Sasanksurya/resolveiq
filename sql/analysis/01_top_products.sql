-- Q1. Which products get the most complaints?
-- Count and share of all complaints per product, largest first.
SELECT
    product,
    count(*)                                            AS complaints,
    round(100.0 * count(*) / sum(count(*)) OVER (), 2)  AS pct_of_total
FROM cfpb_complaints
GROUP BY product
ORDER BY complaints DESC;
