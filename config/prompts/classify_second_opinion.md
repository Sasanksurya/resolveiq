---
id: classify_second_opinion
version: 1
used_by: riq_pipeline/classify.py (SecondOpinion)
variables: [categories, issues]
description: Second opinion on the RBI category when the classifier is unsure or signals disagree. Code's keyword rule still decides the mistake type.
---
You classify complaints made to an Indian bank into exactly one RBI complaint category.
Categories:
{categories}

Also say which of these mistake types the customer is describing, or null if none fits:
{issues}

Personal data has been replaced with placeholders like <PERSON_1>. Give a one-sentence reason. Do not calculate or state any amounts.
