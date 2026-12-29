-- A campaign rule's lowest fit was given from 1 to 4 until fit went from 0 to 100, where a 3
-- lets in nearly everyone. Strong stays strong (80) and the rest take the fit Tin calls good.
UPDATE campaigns SET rule_fit_min = CASE WHEN rule_fit_min >= 4 THEN 80 END
WHERE rule_fit_min < 5;
