"""Alert job: first run creates a baseline; a later change >= threshold or a tier change triggers an alert."""
from app import config
from app.alerts import job


def _score(hub_id, overall, tier):
    return {"hub_id": hub_id, "hub": hub_id, "overall": overall, "tier": tier,
            "categories": {"winter": {"score": overall}}}


def test_baseline_then_change(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    sent = []
    monkeypatch.setattr(job.httpx, "post", lambda url, json, timeout: sent.append(json) or _Ok())

    monkeypatch.setattr(job.service, "all_scores", lambda force=False: [_score("a", 50.0, "medium"), _score("b", 30.0, "low")])
    first = job.check("http://hook")
    assert first["baseline_created"] == ["a", "b"] and first["changes"] == []

    # a: +1 point (below threshold, same tier) -> no alert; b: crosses into medium -> alert
    monkeypatch.setattr(job.service, "all_scores", lambda force=False: [_score("a", 51.0, "medium"), _score("b", 36.0, "medium")])
    second = job.check("http://hook")
    assert [c["hub_id"] for c in second["changes"]] == ["b"]
    assert second["changes"][0]["delta"] == 6.0
    assert sent and sent[0]["type"] == "hub_risk_changed"


class _Ok:
    def raise_for_status(self):
        return None
