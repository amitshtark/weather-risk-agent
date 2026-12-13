"""The eval's hallucination check must catch invented numbers and accept grounded or rounded ones."""
from evals.run import ungrounded_numbers

CALLS = [{"name": "explain_hub_score", "ok": True, "args": {"hub_id": "dallas"},
          "result": {"overall": 59.8, "overall_rank": "5 of 13", "hazards_by_score": [
              {"hazard": "severe_storm", "score": 72.6}, {"hazard": "flood", "score": 44.9}]}}]


def ans(text, key_points=()):
    return {"answer": text, "key_points": list(key_points), "assumptions": []}


def test_grounded_numbers_pass():
    assert ungrounded_numbers(ans("Dallas scores 59.8, rank 5 of 13; severe storms 72.6."), CALLS, []) == []


def test_rounded_and_methodology_numbers_pass():
    # 73 ~ 72.6, 60 is the documented high-tier threshold, 0.5 a documented weight
    assert ungrounded_numbers(ans("About 73 for storms; high tier starts above 60; NRI weight 0.5."), CALLS, []) == []


def test_difference_between_grounded_numbers_passes():
    assert ungrounded_numbers(ans("Storms exceed flood by 27.7 points."), CALLS, []) == []


def test_invented_number_is_caught():
    assert ungrounded_numbers(ans("Dallas had 87.3% hail damage probability."), CALLS, []) == ["87.3"]


def test_invented_number_in_key_points_is_caught():
    assert ungrounded_numbers(ans("ok", ["Expected loss is $4,200,000 per year"]), CALLS, []) == ["4,200,000"]


def test_numbers_from_the_question_are_allowed():
    assert ungrounded_numbers(ans("You asked about 2019."), [], ["What happened in 2019?"]) == []


def test_select_cases_by_tags():
    from evals.run import select_cases
    cases = [{"id": "a", "tags": ["core", "smoke"]}, {"id": "b", "tags": ["core", "edge"]},
             {"id": "c", "tags": ["hallucination"]}, {"id": "d"}]
    ids = lambda cs: [c["id"] for c in cs]  # noqa: E731
    assert ids(select_cases(cases, tags=["smoke", "hallucination"])) == ["a", "c"]   # any-of
    assert ids(select_cases(cases, all_tags=["core", "edge"])) == ["b"]               # all-of
    assert ids(select_cases(cases, tags=["core"], exclude=["smoke"])) == ["b"]        # exclude
    assert ids(select_cases(cases, only=["a", "c"], tags=["core"])) == ["a"]          # filters combine
    assert ids(select_cases(cases)) == ["a", "b", "c", "d"]


def test_weights_shown_as_percentages_are_grounded():
    calls = [{"name": "x", "ok": True, "args": {}, "result": {"weight": 0.714}}]
    assert ungrounded_numbers(ans("NRI carries 71.4% of the weight."), calls, []) == []
