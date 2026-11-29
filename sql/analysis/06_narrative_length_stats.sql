-- Q6. How long are complaint narratives (in characters)?
-- Overall first, then per product ordered by median length.
-- Useful for choosing truncation lengths for embeddings and LLM prompts.
WITH lens AS (
    SELECT product, char_length(consumer_complaint_narrative) AS n_chars
    FROM cfpb_complaints
)
SELECT
    'ALL PRODUCTS' AS product,
    count(*)       AS complaints,
    min(n_chars)   AS min_chars,
    percentile_disc(0.5) WITHIN GROUP (ORDER BY n_chars) AS median_chars,
    round(avg(n_chars))                                  AS mean_chars,
    percentile_disc(0.9) WITHIN GROUP (ORDER BY n_chars) AS p90_chars,
    max(n_chars)   AS max_chars
FROM lens
UNION ALL
SELECT * FROM (
    SELECT
        product, count(*), min(n_chars),
        percentile_disc(0.5) WITHIN GROUP (ORDER BY n_chars),
        round(avg(n_chars)),
        percentile_disc(0.9) WITHIN GROUP (ORDER BY n_chars),
        max(n_chars)
    FROM lens
    GROUP BY product
    ORDER BY 4 DESC
) per_product;
