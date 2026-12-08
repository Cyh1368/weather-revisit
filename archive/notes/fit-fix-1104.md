# fit-fix-1104.md

Right now, at several days of trading, we have several tens of traded weather contracts along with their recorded temperatures, the model predictions, etc. Currently, the wins do not outperform losses. I looked at the historical trade visualizer, and I notice critical problems with the temperature fitting. Often, the fitted curve is non-physical or deviates from the actual curve significantly.

For example, in `KXHIGHTSEA-26NOV04-B57.5` and `KXHIGHMIA-26NOV04-B85.5` our weather model predicted that the temperature will go down immediately and drastically, while in reality it went up for quite a long time and that is why we lost the contract. These two cases are particularly obvious because the model predicts that the temperature will suddenly drop, which is intuitively not physical at all.

In `KXHIGHDEN-26NOV04-B56.5` the model underestimated the actual rise of temperature by over 3 degrees Fahrenheit, which led to loss in the contract.

Even in a lot of cases where the model won, we wrongly estimated the temperature. `KXHIGHTSFO-26NOV04-B69.5`, `KXHIGHTBOS-26NOV04-T77`, `KXHIGHPHIL-26NOV04-B76.5` are some dangerous examples. Even when we did win, we actually could have lost given how bad our current model is.

You should be able to recreate the retrospective model temperature prediction on future temperatures. First, recreate the historical model predictions so that you make sure you are collecting the right data that are available in live trading.

By comparing the fitted curve to the actual future temperature, you should be able to create a quantitative measure of how good the weather model is, and thus figure out how we can improve on it. Some possible things you might want to look into include changing the time range of the fit, rely less / more on recent observations, etc. You may want to try discarding our current fit model and instead try the following hypothesis: It seems that for a given location, the shape of the temperature curve in a given day wouldn't change so much. Would it be helpful to, for example, take a simple average (after shifting them so that peaks match, for example) of the temperature-time relationships of the past few days, and use that to fit the temperature today? More generally, can you use weather data from the previous days to infer something about the temperature today?

Do research into this and come up with the optimal fit model. Given the size of our sample, you should worry less about overfitting and instead try to come up with something that is accurate. Make sure that your fit model can be used during live trading.
