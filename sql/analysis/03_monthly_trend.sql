-- Q3. How does complaint volume move month by month?
-- Note: the window is 2023-01-02 to 2024-12-23, so the first and last
-- months are slightly partial. The sample is uniform, so the shape
-- mirrors the full snapshot.
SELECT
    to_char(date_trunc('month', date_received), 'YYYY-MM') AS month,
    count(*)                                               AS complaints,
    count(*) - lag(count(*)) OVER (ORDER BY date_trunc('month', date_received))
                                                           AS change_vs_prev_month
FROM cfpb_complaints
GROUP BY date_trunc('month', date_received)
ORDER BY month;
