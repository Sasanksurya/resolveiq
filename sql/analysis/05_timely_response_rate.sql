-- Q5. How often do companies respond on time?
-- Overall rate first, then per product (lowest rate first).
-- Rows with NULL timely_response are excluded from the rate.
SELECT
    'ALL PRODUCTS'                                                          AS product,
    count(*) FILTER (WHERE timely_response IS NOT NULL)                     AS answered,
    count(*) FILTER (WHERE timely_response = false)                         AS not_timely,
    round(100.0 * avg(timely_response::int), 2)                             AS timely_pct
FROM cfpb_complaints
UNION ALL
SELECT * FROM (
    SELECT
        product,
        count(*) FILTER (WHERE timely_response IS NOT NULL),
        count(*) FILTER (WHERE timely_response = false),
        round(100.0 * avg(timely_response::int), 2)
    FROM cfpb_complaints
    GROUP BY product
    ORDER BY 4, 1
) per_product;
