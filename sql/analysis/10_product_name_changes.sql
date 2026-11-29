-- Q10. Which product names changed over time? (input to Stage 3 normalisation)
--
-- Part A: every product with its first and last date seen, labelled as
-- retired (not seen in the last 30 days of data while others are),
-- new (first seen more than 30 days after the data starts), or continuous.
WITH bounds AS (
    SELECT min(date_received) AS data_start, max(date_received) AS data_end
    FROM cfpb_complaints
),
spans AS (
    SELECT product, min(date_received) AS first_seen, max(date_received) AS last_seen,
           count(*) AS complaints
    FROM cfpb_complaints
    GROUP BY product
)
SELECT
    s.product, s.first_seen, s.last_seen, s.complaints,
    CASE
        WHEN s.last_seen  < b.data_end   - 30 THEN 'retired'
        WHEN s.first_seen > b.data_start + 30 THEN 'new'
        ELSE 'continuous'
    END AS status
FROM spans s CROSS JOIN bounds b
ORDER BY status, s.first_seen, s.product;

-- Part B: suggested old -> new mapping. For each retired product's
-- sub-product, find the product(s) that carry the same sub-product name
-- after the retired product disappears.
WITH spans AS (
    SELECT product, max(date_received) AS last_seen
    FROM cfpb_complaints
    GROUP BY product
),
retired AS (
    SELECT product, last_seen
    FROM spans
    WHERE last_seen < (SELECT max(date_received) - 30 FROM cfpb_complaints)
),
old_pairs AS (
    SELECT c.product AS old_product, c.sub_product, count(*) AS old_rows
    FROM cfpb_complaints c JOIN retired r USING (product)
    GROUP BY 1, 2
),
new_pairs AS (
    SELECT c.product AS new_product, c.sub_product, count(*) AS new_rows
    FROM cfpb_complaints c
    WHERE c.date_received > (SELECT max(last_seen) FROM retired)
    GROUP BY 1, 2
)
SELECT o.old_product, o.sub_product, o.old_rows,
       coalesce(n.new_product, '(no same-named sub-product later)') AS new_product,
       n.new_rows
FROM old_pairs o
LEFT JOIN new_pairs n USING (sub_product)
ORDER BY o.old_product, o.old_rows DESC, n.new_rows DESC NULLS LAST;
