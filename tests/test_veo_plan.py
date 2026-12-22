import json
from decimal import Decimal
from pathlib import Path

import pytest

from scripts.check_veo_plan import check, main


@pytest.fixture
def plan():
    sample = Path(__file__).parents[1] / "docs/shot_design/veo_plan.template.json"
    data = json.loads(sample.read_text(encoding="utf-8"))
    data.update(episode="test", veo_allowed=True, rough_cut={"ru": "ru.mp4", "en": "en.mp4"},
                review="В обеих версиях видно, как размягчилась картошка.")
    for shot in data["shots"].values():
        shot["reason"] = "Один ракурс подходит обоим языкам."
    data["shots"]["s03"]["frame_check"] = "Видны обе руки, вилка и пар."
    return data


@pytest.mark.parametrize("fmt,limit", [("boss", 2), ("short", 3), ("education", 5),
                                       ("recipe", 6), ("story", 8)])
def test_budget_by_format_counts_shared_shot_once(plan, fmt, limit):
    plan["format"] = fmt
    for i in range(limit - 1):
        plan["shots"][str(i)] = dict(plan["shots"]["s03"])
    assert f"{limit}/{limit}" in check(plan, "s03", 0)
    plan["shots"]["en_only"] = dict(plan["shots"]["s03"], languages=["en"])
    with pytest.raises(ValueError, match="Пересоберите"):
        check(plan, "en_only", 0)


def test_archive_and_local_do_not_spend_quota(plan):
    del plan["shots"]["s03"]
    assert "0/6" in check(plan)
    for key in ("s01", "s02"):
        with pytest.raises(ValueError, match="не предусмотрена"):
            check(plan, key, 0)


@pytest.mark.parametrize("status", ["pending", "received", "accepted"])
def test_no_repeat_on_timeout_download_or_acceptance(plan, status):
    plan["attempts"] = [dict(id="xyz", shot="s03", status=status)]
    with pytest.raises(ValueError, match="xyz"):
        check(plan, "s03", 0)


def test_retake_needs_a_fix_and_is_shared_even_after_edit(plan):
    plan["attempts"] = [dict(id="1", shot="s03", status="rejected")]
    with pytest.raises(ValueError, match="правку"):
        check(plan, "s03", 0)
    plan["attempts"][0]["correction"] = "Вилка исчезает. Изменить хват в стартовом кадре."
    check(plan, "s03", 0)
    plan["attempts"].append(dict(id="2", shot="s03", status="accepted"))
    plan["shots"]["en"] = dict(plan["shots"].pop("s03"), languages=["en"])
    assert "2/6" in check(plan, "en", 0)
    plan["attempts"].append(dict(id="3", shot="en", status="failed", correction="Смена угла"))
    with pytest.raises(ValueError, match="уже использован"):
        check(plan, "en", 0)


def test_pre_submit_failure_needs_evidence(plan):
    plan["attempts"] = [dict(id="1", shot="s03", status="not_submitted")]
    with pytest.raises(ValueError, match="подтверждение"):
        check(plan, "s03", 0)
    plan["attempts"][0]["evidence"] = "Syntax Veo not submitted: no frame or prompt sent"
    assert "в журнале 0" in check(plan, "s03", 0)


@pytest.mark.parametrize("field,value", [("review", ""), ("rough_cut", {"ru": "ru.mp4"}),
                                        ("veo_allowed", False), ("veo_allowed", "true")])
def test_preflight_cannot_skip_review_or_permission(plan, field, value):
    plan[field] = value
    with pytest.raises(ValueError):
        check(plan, "s03", 0)


@pytest.mark.parametrize("value", [None, -1, True, Decimal("NaN"), Decimal("0.001")])
def test_no_automatic_paid_fallback(plan, value):
    with pytest.raises(ValueError):
        check(plan, "s03", value)


def test_cli_checks_price_without_submitting(plan, tmp_path, monkeypatch, capsys):
    path = tmp_path / "plan.json"
    plan["max_price"] = 6
    src = json.dumps(plan)
    path.write_text(src)
    monkeypatch.setattr("sys.argv", ["check", str(path), "--next", "s03", "--price", "6"])
    main()
    assert "Проверен план s03" in capsys.readouterr().out
    assert path.read_text() == src


def test_explicit_total_includes_reserve_and_planned_shots(plan):
    plan["max_requests"] = 1
    check(plan, "s03", 0)
    plan["attempts"] = [dict(id="1", shot="s03", status="failed", correction="Сменить план")]
    with pytest.raises(ValueError, match="нет места"):
        check(plan, "s03", 0)
    plan["max_requests"] = 2
    check(plan, "s03", 0)
    plan["shots"]["extra"] = dict(plan["shots"]["s03"])
    with pytest.raises(ValueError, match="нет места"):
        check(plan, "s03", 0)


def test_duplicate_json_keys_do_not_silently_discard_history(tmp_path, monkeypatch, capsys):
    path = tmp_path / "duplicate.json"
    path.write_text('{"attempts":[{}],"attempts":[]}')
    monkeypatch.setattr("sys.argv", ["check", str(path)])
    with pytest.raises(SystemExit):
        main()
    assert "Повторяющийся ключ" in capsys.readouterr().err


def test_frame_review_and_stable_attempt_ids(plan):
    shot = plan["shots"]["s03"]
    shot["frame_check"] = ""
    with pytest.raises(ValueError, match="кадра"):
        check(plan, "s03", 0)
    plan["attempts"] = [dict(id="1", shot="s03", status="pending")] * 2
    with pytest.raises(ValueError, match="уникальный"):
        check(plan)
