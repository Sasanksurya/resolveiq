-- Q2. What are the top 3 issues within each product?
-- Share is the issue's share of that product's complaints.
WITH issue_counts AS (
    SELECT
        product,
        issue,
        count(*) AS complaints,
        round(100.0 * count(*) / sum(count(*)) OVER (PARTITION BY product), 1) AS pct_of_product,
        row_number() OVER (PARTITION BY product ORDER BY count(*) DESC, issue) AS rank_in_product
    FROM cfpb_complaints
    GROUP BY product, issue
)
SELECT product, rank_in_product, issue, complaints, pct_of_product
FROM issue_counts
WHERE rank_in_product <= 3
ORDER BY product, rank_in_product;
