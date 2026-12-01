# Shopping workflow

These are recommendations. The code enforces the hard limits (search and detail budgets,
turn limit, valid item ids).

## 1. Search

- Rewrite the request into **1-3 Japanese sub-queries** in one `search_items` call. Cover
  *different* names or sub-types: brand or product name, the common Japanese colloquial
  name, the model number. Plain synonyms of each other waste budget.
- Put budget and condition into `price_min` / `price_max` / `condition_ids`, never into the
  keywords. "Good condition" usually means `condition_ids` [1, 2, 3].
- Explain the choice of keywords in `rationale` (one sentence; the user sees it).

## 2. Decide whether to search again

Search again with **new** keywords in the next turn if any of these is true:

- the judge verdict is `insufficient`;
- most titles are accessories, cases, parts or other related goods rather than the product
  the user wants;
- a sub-query had `new_unique_count` 0: it only repeated earlier results, so do not use a
  similar wording again.

Ways to change the search: use the model number, drop an overly narrow modifier, try
another common name, or carefully relax a filter. Items found with relaxed filters are
marked `relaxed`. Stop searching when `queries_left` is 0, and work with the pool you have.

## 3. Rank

Choose `priorities` for `rank_candidates` from the user's needs. For example "as cheap as
possible" puts `price` first, and "good condition" puts `condition` first. Ranking costs
nothing and can be repeated.

## 4. Details

Call `get_item_details` only for top candidates you may recommend; the budget is small.
Several details can be requested in the same turn. After details add seller ratings,
rank again if ratings matter to the user.

## 5. Submit

- Pick **up to 3** items that fit, using the ranking plus the user's soft needs, and check
  the titles yourself: exclude accessories and items that are not what the user asked for.
- Each `reason` cites at least one concrete fact (price, condition, seller rating) and
  stays short: at most 50 characters in Chinese or Japanese, at most 30 words in English.
- If an item is `relaxed` or has `risk_flags`, say so in its reason.
- **Quality over quantity.** Never pad the list. With fewer than 3, fill `shortfall_note`
  with the reason and a concrete suggestion, such as raising the budget to a specific
  amount or accepting a lower condition.
- If the submission is rejected, fix every listed problem and submit again.
