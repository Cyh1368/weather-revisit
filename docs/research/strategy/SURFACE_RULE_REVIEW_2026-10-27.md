# Surface auto-trade rule review — 2026-10-27

## Scope and limitations

This is a prospective-data replay of the nine weather positions first observed in
`data/portfolio_history` from October 24–27. Entry-time temperatures come from the
saved five-minute series; ensemble summaries are the last archived snapshot before
entry. Outcomes and contract semantics were verified against Kalshi's public market
API. Only one trade (Seattle on October 27) was placed by the new auto-entry path;
the others are useful held-position comparisons, not a full reconstruction of every
opportunity the rule could have taken.

The sample is too small to estimate calibrated probabilities or optimize a large
parameter grid. The selected rules are deliberately simple and must be evaluated
prospectively.

## Entry replay

| Contract | Held side | Side cost | Ensemble direction | Outcome |
|---|---:|---:|---|---:|
| Boston <57, Oct 24 | NO | 78¢ | Contradicted | Loss |
| Atlanta 71–72, Oct 25 | YES | 69¢ | Contradicted | Loss |
| Austin 81–82, Oct 25 | NO | 74¢ | Contradicted | Loss |
| Chicago 72–73, Oct 25 | NO | 76¢ | Confirmed | Win |
| Denver <59, Oct 26 | YES | 97¢ | Confirmed | Win |
| Los Angeles 75–76, Oct 26 | NO | 82¢ | Confirmed | Win |
| Seattle 61–62, Oct 26 | NO | 95¢ | Confirmed | Win |
| Houston 80–81, Oct 27 | NO | 95¢ | Confirmed | Likely win; market 99¢ NO |
| Seattle 56–57, Oct 27 | NO | 69¢ | Confirmed | Loss; market 99¢ YES |

The combination of ensemble directional agreement and a 75¢ minimum executable
price retains all five winners and rejects all four losers in this sample. Chicago
sets the observed lower boundary at 76¢. This is a classification observation, not
an out-of-sample performance claim.

## Rejected alternatives

- **Harmonic residual sigma:** Seattle's entry replay was 0.83–0.88°F versus roughly
  0.60–1.21°F for the comparison trades. It does not separate winners from losers.
- **Global ±2°F magnitude stress:** this blocks the Seattle failure but structurally
  penalizes one-degree bounded buckets much more than threshold contracts. There is
  no portfolio-wide evidence supporting it.
- **Absolute model/ensemble temperature tolerance:** Denver differed by about 8.5°F,
  but both estimates selected the correct <59°F side. Direction is informative here;
  absolute proximity is not.
- **Restoring an 8-point edge floor:** Houston's useful trade had only about 4–5
  points of robust edge. Raising the edge threshold removes this kind of trade while
  failing to address the actual Seattle pattern.

## Implemented prospective rule

1. Follow only the market-favored side and require its executable price to be at
   least 75¢.
2. Require the independent ensemble mean to select the same contract side, using
   half-degree rounding boundaries.
3. Require model edge of at least 4 points after executable cost and estimated fee.
4. Require at least 4¢ maximum remaining profit after estimated fee.
5. Retain the peak-time sweep and ±1°F magnitude stress.
6. Keep model-versus-ensemble temperature distance in the payload and ledger as a
   diagnostic, but do not veto a trade when both select the same side.

Log every gate input. Revisit the 75¢ boundary after at least 30 prospective
qualifying decisions, including rejected candidates; do not tune it from winners
alone.
