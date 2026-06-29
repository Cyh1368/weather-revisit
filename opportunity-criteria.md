Please update the criteria for surfaced opportunities and install relevant sliders, dropdowns, etc.

- local time between 12pm and 7pm [create report time slider], and
- across the peak time sweep from local time 2pm to local time 6pm [create sweep interval slider], at least p_0=75% of the peak time values give a positive edge (model prob - kalshi prob), and at least p_1=25% of peak time values satisfy (model prob > min_prob=75% and edge > min_edge = 20%), or
- at least 75% of the peak time values give a negative edge (model prob - kalshi prob), and at least p_1=25% of peak time values satisfy ( model prob < 25% = (1-min_prob) and edge > 20%) 